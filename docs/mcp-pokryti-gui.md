# Pokrytí GUI funkcí MCP nástroji (body 116–144)

Tabulka mapuje **všechny routy `gui/app.py`** (99 rout vč. mountu
`/static`, stav po bodu 144) na MCP nástroj, nebo na zdůvodněnou
výjimku. Žádný řádek není prázdný: funkce, které přes MCP záměrně nejdou,
mají v sloupci „MCP nástroj / výjimka“ důvod a v poznámce náhradní cestu.

Legenda původu nástroje:

- bez značky — existující nástroj (`mcp_server/service_layer.py`, body do 112),
- `(113)` až `(144)` — nový nástroj fází 3a–5 a bodů 125–144
  (`tools_production.py`, `tools_products.py`, `tools_manager.py`,
  `tools_etsy.py`, `tools_files.py`, `tools_system.py`),
- **VÝJIMKA** — vědomě bez MCP nástroje (rozhodování schválení, OAuth,
  tajné hodnoty, interaktivní prohlížeč, statické soubory/šablony stránky).

Zápisy mají `dry_run` + `idempotency_key`; živé Etsy zápisy a destruktivní
nástroje jsou dvoufázové (`dry_run=True` → `confirm_token` → živé provedení)
a schvalovací/licenční brány řídicí vrstvy platí stejně jako v GUI.

## GUI routy → MCP nástroj / výjimka

| Routa | Funkce GUI | MCP nástroj / výjimka | Poznámka |
|---|---|---|---|
| `GET /` | Přehled (dashboard, poslední úlohy) | `dashboard` (116), `jobs_list` | Agregace skladu/fronty/tokenu/úloh/watchdogu vč. posledního sync reportu. |
| `GET /manager` | Přehled řídicí vrstvy s filtry | `manager_overview` | Filtry kategorie/stav/období stejně jako stránka. |
| `POST /manager/import` | Import skladu, souborů a výzkumů do DB | `manager_import_products`, `manager_import_product_files`, `manager_import_research_runs` | Idempotentní; cesty jen uvnitř povolených kořenů (bod 102). |
| `GET /manager/research` | Gemini Deep Research: generátor zadání a seznam uložených rešerší | `manager_gemini_research_prompt`, `manager_gemini_research_list` (144) | Běh rešerše je ruční v Gemini (free plán); žádná síť/API. |
| `POST /manager/research/import` | Import zprávy z Gemini (text nebo .md/.txt export) do research_runs | `manager_gemini_research_import` (144) | W, dry-run/idempotence; soubor GUI = text zprávy přes MCP. |
| `GET /manager/opportunities` | Fronta příležitostí podle skóre | `manager_opportunity_queue` | Zápisy příležitostí viz sekce bez GUI routy (115). |
| `GET /manager/approvals` | Čekající schválení majitele | `manager_pending_approvals` | Žádost zakládá `manager_request_approval`. |
| `POST /manager/approvals/{id}/decide` | Rozhodnutí o schválení | **VÝJIMKA** — rozhoduje jen majitel | MCP rozhodnutí nevystavuje; schválení/veto jen v GUI (owner authority). |
| `GET /manager/candidates` | Dávky/kandidáti, kontaktní list, kontroly, výběr, retence, fonty/upscaler/kompozice/mockupy, Cloudflare kvóta/diagnostika/odhad | `manager_generation_batches_list`, `manager_generation_batch_detail`, `manager_generation_candidates_list`, `manager_generation_retention_preview` (126), `manager_generation_fonts_list`, `manager_generation_upscaler_diagnostics` (127), `manager_generation_cloudflare_diagnostics`, `manager_generation_quota_status`, `manager_generation_quota_estimate` (128) | Složená stránka bodů 126–128. Živé generování nemá GUI tlačítko; MCP `manager_generation_cloudflare_generate` (X, dvoufázově) až po potvrzení majitele. |
| `POST /manager/candidates/fonts` | Registrace licencovaného fontu | `manager_generation_font_register` (127) | Font i doklad v povolených kořenech, SHA-256 do registru. |
| `POST /manager/candidates/{id}/compose` | Lokální kompozice a tisk vybraného kandidáta vč. QC brány | `manager_generation_compose_candidate` (127, 131, 143) | Master/tisky/ZIP/náhledy/mockupy vč. šablon z editoru mockupů, QC metriky/fallback a licenční hashe. |
| `POST /manager/candidates/{id}/mockups` | Mockupy z masteru kandidáta | `manager_generation_mockups_create` (127, 143) | Vlastní scény, šablony z editoru mockupů nebo evidovaná externí šablona. |
| `POST /manager/candidates/migrate` | Aktualizace DB na schéma kandidátů | `manager_import_product_files` | Zápisová migrace se zálohou; MCP import migruje existující DB. |
| `POST /manager/candidates/batches` | Založení dávky kandidátů | `manager_generation_batch_create` (126) | Nic negeneruje. |
| `POST /manager/candidates/{id}/decide` | Kontroly a výběr/zamítnutí kandidáta majitelem | `manager_generation_candidate_checks_set`, `manager_generation_candidate_select`, `manager_generation_candidate_reject` (125–126) | MCP výběr/zamítnutí jen s `owner_confirmed=true` po rozhodnutí majitele. |
| `POST /manager/candidates/retention-cleanup` | Retenční úklid nevybraných souborů | `manager_generation_retention_cleanup` (126) | GUI potvrzení zaškrtávátkem; MCP dvoufázově + potvrzení majitele. |
| `GET /manager/candidates/{id}/thumbnail` | Miniatura kandidáta | `manager_generation_candidate_thumbnail` (126) | Base64 JPEG; hashově změněný soubor se nevrací. |
| `GET /manager/candidates/contact-sheet` | Kontaktní list dávky/produktu | `manager_generation_contact_sheet_create` (126) | MCP list ukládá do 03_Metadata/contact-sheets. |
| `POST /manager/analytics/import-traffic` | Import snapshotu návštěvnosti CSV | `manager_analytics_import_traffic` (115, 123) | Obsah CSV místo uploadu souboru z prohlížeče; dimenze shop_total/traffic_source/listing/listing_source/search_term. |
| `POST /manager/analytics/import-orders` | Import CSV objednávek | `manager_analytics_import_orders` (115) | Totéž pro objednávky. |
| `POST /manager/analytics/collect-api-snapshots` | Read-only sběr denních API snapshotů | `manager_listing_api_snapshots_collect` (133) | X dvoufázově přes MCP; GUI vyžaduje potvrzení checkboxem, na Etsy nic nemění. |
| `GET /manager/health` | Listing health, další krok, seed poplatků a API snapshoty | `manager_listing_health`, `manager_fee_rates_seed_cz`, `manager_listing_api_snapshots_list`, `manager_listing_api_snapshots_increments` (132–134) | Read-only health; seed má dry-run a konflikt bez přepsání. |
| `POST /manager/fee-rates/seed-cz` | Seed potvrzených CZ/EUR poplatků | `manager_fee_rates_seed_cz` (132) | W, dry-run/idempotency/audit; GUI potvrzení checkboxem. |
| `GET /manager/analytics` | KPI dashboard, zdroje, fráze, listingy, diagnostika a denní API snapshoty | `manager_analytics_dashboard`, `manager_weekly_report`, `manager_listing_api_snapshots_list`, `manager_listing_api_snapshots_increments` (133) | API čítače jsou samostatná sekce, ne Stats visits. |
| `GET /manager/monitoring` | Provozní monitoring | `manager_monitoring`, `etsybrowser_health` | Health navíc commit/uptime/scope bez tajemství. |
| `GET /etsy` | Stav připojení, OAuth, sync report | `etsy_status`, `dashboard` (sync report), `etsy_test_connection` (116, OAuth stav) | Hodnoty tokenů se nevrací. |
| `POST /etsy/test` | Test spojení s Etsy API | `etsy_test_connection` (116) | Živé get_shop_info + stav tokenu/OAuth. |
| `POST /etsy/sync` | Synchronizace listingů z Etsy | `start_etsy_sync` | Úloha; výsledek přes `jobs_get`/`job_result`. |
| `POST /etsy/connect` | Připojení k Etsy (OAuth) | **VÝJIMKA** — interaktivní OAuth | Autorizace v prohlížeči majitele; MCP jen čte stav tokenu. |
| `GET /settings` | Nastavení vč. maskovaných tajemství | `settings_get` (116), `print_sizes_get` (116) | Tajné hodnoty jen nastaveno/nenastaveno, e-mail maskovaný. |
| `POST /settings` | Uložení nastavení | `settings_update` (116), `print_sizes_update` (116) | Jen netajné volby z whitelistu; **tajné klíče/hesla VÝJIMKA** — jen GUI na notebooku. Cesty se obnoví bez restartu (bod 102). |
| `GET /generate` | Stránka výroby (výzkumy, fronta, odhad) | `research_list`, `queue_list` (113), `generation_estimate`, `research_settings`, `topics_list` (113), `mockup_backgrounds_list` (113) | Složená stránka = více čtecích nástrojů. |
| `GET /generate/prompts` | Editor prompts.json | `prompts_get` (113) | — |
| `POST /generate/prompts` | Uložení prompts.json | `prompts_save` (113) | Validace jako GUI. |
| `GET /generate/research-prompt` | Stažení promptu pro externí AI | `research_prompt` (113) | Text promptu místo přílohy. |
| `POST /generate/research` | Průzkum trhu jako úloha | `research_start` (113) | — |
| `POST /generate/research/import` | Import výzkumu z JSON | `research_import` (113) | — |
| `POST /generate/research/{id}/build` | Bundle z výzkumu | `research_build_bundle` (113) | — |
| `POST /generate/bundle` | Generování bundlu podle tématu | `generation_bundle_start` (113) | Dílčí kroky umí i `start_seo_generation`/`start_image_generation`. |
| `POST /generate/variants` | Varianty/pozadí mockupů | `generation_variants_start` (113) | — |
| `POST /generate/upload` | Nahrání obrázků do fronty | `queue_upload` (113) | Base64 místo multipart uploadu. |
| `GET /generate/queue/thumbnail` | Miniatura obrázku fronty | `queue_thumbnail` (113) | Base64 JPEG. |
| `GET /generate/queue/crops` | Přehled ořezů tiskových velikostí | `queue_crops` (113) | — |
| `GET /generate/queue/crop-preview` | Náhled ořezu | `queue_crop_preview` (113) | Base64 JPEG. |
| `POST /generate/queue/delete` | Smazání souboru z fronty | `queue_delete` (113) | D, dvoufázově s confirm_tokenem. |
| `POST /generate/queue/order` | Pořadí fronty | `queue_order_set` (113) | — |
| `POST /generate/solo` | Zpracování fronty (SOLO) | `generation_solo_start` (113) | Vč. výběru souborů. |
| `POST /generate/topics` | Uložení témat fronty | `topics_save` (113) | Čtení `topics_list` (113). |
| `POST /generate/list` | Generování ze seznamu prompts.json | `generation_list_start` (113) | — |
| `POST /generate/archive` | Archivace vstupní fronty | `queue_archive` (113) | Úloha. |
| `GET /mockups` | Mockupy: šablony, zdroje artu | `mockup_templates`, `mockup_art_sources` (114) | Globální art GUI se přes MCP nepoužívá, zdroj je explicitní. |
| `GET /mockups/template/{name}` | Obrázek šablony mockupu | `mockup_template_get` (114), `mockup_render_preview` | Detail/rám šablony + render; surový soubor šablony se nevrací. |
| `GET /mockups/art/image` | Aktuální art obrázek GUI | `mockup_art_sources` (114) | Globální stav GUI záměrně bez nástroje; zdroje se vybírají explicitně. |
| `GET /mockups/render` | Render mockupu (náhled/stažení) | `mockup_render_preview`, `mockup_render_source` (114) | Base64 JPEG; explicitní zdroj místo globálního artu. |
| `POST /mockups/art` | Nahrání art obrázku | `mockup_render_source` (114, `source_type='upload'`) | Base64 místo multipart; globální art se nemění. |
| `POST /mockups/art/clear` | Odebrání nahraného artu | `mockup_render_source` (114) | Není co mazat: MCP globální art nedrží, zdroj je per-volání. |
| `POST /mockups/art/from-queue` | Art z fronty | `mockup_render_source` (114, `source_type='queue'`) | — |
| `POST /mockups/art/from-product` | Art z produktu | `mockup_render_source` (114, `source_type='product'`) | — |
| `POST /mockups/save` | Uložení mockupu k produktu | `mockup_save_to_product`, `mockup_save_source_to_product` (114) | Druhý s explicitním zdrojem. |
| `GET /mockups/editor` | Editor rámu a licence šablony | `mockup_template_get` (114, 143) | Body/kategorie/velikost/licence/použitelnost; kreslení rámu je GUI, data jdou přes MCP. |
| `POST /mockups/editor/save` | Uložení rámu šablony | `mockup_template_save` (114) | Volitelně i `license_evidence`. |
| `POST /mockups/editor/license` | Uložení licence šablony | `mockup_template_save` (143, `license_evidence`) | Registr `data/mockup_template_licenses.json`. |
| `POST /mockups/editor/remove` | Smazání konfigurace šablony | `mockup_template_remove` (114) | — |
| `GET /uploader` | Selenium upload: CSV, selektory, údaje | `csv_products_get` (116), `selectors_status` (116), `fallback_log_list` (116) | Přihlašovací údaje jen jako ano/ne v předkontrole uploadu. |
| `POST /uploader/csv` | Uložení products.csv | `csv_products_save` (116) | Validace řádků jako GUI editor. |
| `POST /uploader/run` | Spuštění Selenium uploadu | `selenium_uploader_start` (116) | X, dvoufázově; jen drafty (bod 94), heslo nikdy přes MCP. |
| `POST /uploader/import` | Doplnění CSV ze skladu | `csv_import_warehouse` (116) | — |
| `POST /uploader/recorder` | Selector Recorder | **VÝJIMKA** — interaktivní prohlížeč na notebooku | Ruční přihlášení a detekce v okně Chrome; čtení stavu přes `selectors_status` (116). |
| `GET /migrate` | Plán migrace starých produktů | `migration_preview` (116) | Zdroj jen uvnitř povolených kořenů. |
| `POST /migrate/run` | Spuštění migrace | `migration_start` (116) | Úloha; cíl je sklad z nastavení (bod 102). |
| `GET /jobs` | Seznam úloh | `jobs_list` | Sdílená fronta GUI+MCP. |
| `GET /jobs/api` | JSON seznam úloh (polling) | `jobs_list` | Polling stránky jako takový je šablona, data kryje nástroj. |
| `GET /jobs/{id}/api` | JSON detail úlohy vč. logu | `jobs_get`, `jobs_log` | — |
| `GET /jobs/{id}` | Detail úlohy | `jobs_get`, `jobs_log`, `job_result` | — |
| `POST /jobs/{id}/cancel` | Zrušení úlohy | `jobs_cancel` | I úlohy spuštěné z GUI. |
| `GET /jobs/{id}/log` | Stažení logu úlohy | `jobs_log` | Text logu místo přílohy. |
| `POST /products/{kind}/{folder}/delivery-url` | Odkaz ke stažení bundlu | `product_delivery_url_set` (114) | — |
| `POST /products/{kind}/{folder}/remove-unverified-link` | Odstranění neověřené vazby | `product_remove_unverified_link` (114) | D, dvoufázově; ověřenou vazbu odmítne. |
| `POST /products/{kind}/{folder}/archive-zip` | Příprava ZIPu ke stažení | `product_archive_zip` (114) | Úloha. |
| `POST /products/{kind}/{folder}/publish` | Nahrání draftu na Etsy | `start_etsy_draft` | Dvoufázově, předkontrola s blokery (bod 103). |
| `POST /products/{kind}/{folder}/activate` | Zveřejnění listingu | `etsy_activate_listing` | Licenční + schvalovací brána jako GUI. |
| `GET /products` | Sklad produktů s filtry | `products_list` | — |
| `POST /products/bulk` | Hromadný ZIP / draft | `products_bulk_zip` (114), `products_bulk_draft` (114) | Limit a předkontrola jako GUI (bod 106). |
| `GET /diagnostics` | Diagnostika klíčů/tokenu/disku | `gui_diagnostics` | Síťové ověření klíčů volitelně parametrem. |
| `GET /health` | Health report skladu („Co doplnit“) | `warehouse_health` (114) | Neplést s `etsybrowser_health` (stav MCP serveru). |
| `GET /products/export.csv` | Export produktů do CSV | `products_export_csv` (114) | CSV text místo přílohy. |
| `GET /products/{kind}/{folder}` | Detail produktu | `product_detail`, `product_media_list` (114) | — |
| `POST /products/{kind}/{folder}` | Úprava produktu (titulek/popis/tagy/cena) | `product_update` (114) | Lokální metadata; živý listing mění `etsy_update_listing` (116). |
| `POST /products/{kind}/{folder}/delete` | Smazání lokálního produktu | `product_delete` (114) | D, dvoufázově + brána mazání evidovaných. |
| `GET /media/{kind}/{folder}/{filename}` | Obrázek produktu | `product_media_get` (114) | Base64 miniatura s limitem. |
| `GET /delivery/{kind}/{folder}/{filename}` | Delivery soubor produktu | `product_media_get` (114, `section='delivery'`), `product_media_list` (114) | Obrázky jako miniatura; ZIP/PDF jen název a velikost (obsah ZIP/PDF přenáší `file_download` (117) po chuncích s hashem). |
| `GET /static/*` | Statické soubory GUI (CSS/JS) | **VÝJIMKA** — statické soubory/šablony stránky | Prezentace GUI, žádná funkce projektu; data kryjí nástroje výše. |

## Funkce bez GUI routy (manager backend a ostatní)

Stručně; detail a risk třídy drží katalog nástrojů. Bez značky = existující,
`(113)`–`(118)` = nové fáze 3a–5.

| Oblast | Funkce | MCP nástroj / výjimka |
|---|---|---|
| Etsy API čtení | Obchod, listing, listingy obchodu | `etsy_shop_info`, `etsy_listing`, `etsy_shop_listings` |
| Etsy API zápis | Úprava listingu vč. živé ceny přes bránu, deaktivace, smazání draftu | `etsy_update_listing` (116), `etsy_deactivate_listing` (116), `etsy_delete_draft` |
| Etsy API čtení | Digitální soubory listingu, taxonomie, test připojení | `etsy_listing_files` (116), `etsy_taxonomy` (116), `etsy_test_connection` (116) |
| Manager čtení | Přehled, příležitosti, schválení, analytika, týdenní report, monitoring | `manager_overview`, `manager_opportunity_queue`, `manager_pending_approvals`, `manager_analytics_dashboard`, `manager_weekly_report`, `manager_monitoring` |
| Manager brány | Žádost o schválení, přechod do výroby, provedení schválené ceny lokálně, blokery publikace, licence stav | `manager_request_approval`, `manager_transition_idea_to_production`, `manager_apply_price_change`, `manager_publication_blockers`, `manager_license_status` |
| Manager ceny | Kalkulace poplatků, doporučená cena, simulace a návrh ceny, sazby, náklady | `manager_price_calculate`, `manager_price_recommendation`, `manager_price_simulate` (115), `manager_price_propose` (115), `manager_fee_rate_add` (115), `manager_costs`, `manager_cost_add` (115) |
| Manager příležitosti | Klíčová slova, niky, ideje a skórování, AI doporučení, konkurence | `manager_keywords`, `manager_keyword_add/update/delete` (115), `manager_niche_add/detail/link_keyword/link_research` (115), `manager_idea_create/score` (115), `manager_ai_recommendation_add`, `manager_ai_recommendations_list` (115), `manager_competitor_import`, `manager_competitor_price_history` (115) |
| Manager plánování | Sezónní kalendář a události, experimenty, kampaně a obsah | `manager_seasonal_calendar`, `manager_seasonal_event_add` (115), `manager_list_experiments`, `manager_experiment_create/baseline/close` (115), `manager_campaign_create` (115), `manager_content_plan/list/mark_published/results` (115), `manager_channel_report` (115) |
| Manager evidence | Checklisty, licenční evidence vč. Pollinations, evidence přímého generování/provenance, dávky/kandidáti/kontaktní list/retence, lokalizace, verze listingů, vazby listingů | `manager_checklist_create/get/complete_item/access_link/mark_ready` (115), `manager_license_evidence_add/add_pollinations/verify` (115), `manager_generation_evidence_record/candidate_select/candidate_reject/asset_evidence_add/provenance_export/evidence_verify` (125), `manager_generation_batch_create/batch_record/batches_list/batch_detail/candidates_list/candidate_detail/candidate_thumbnail/candidate_checks_set/contact_sheet_create/retention_preview/retention_cleanup` (126), `manager_generation_fonts_list/font_register/upscaler_diagnostics/compose_candidate/mockups_create` (127), `manager_generation_cloudflare_diagnostics/quota_status/quota_estimate/cloudflare_generate` (128), `manager_localization_create/human_review` (115), `manager_listing_versions_list`, `manager_listing_version_update/restore` (115), `manager_listing_links_list`, `manager_listing_link_mark_verified/unverified` (115) |
| Manager zálohy | Záloha DB, lokální/cloud balíček, stav a nahrání na Google Drive, ověření záloh, obnova DB | `manager_backup_database`, `manager_cloud_backup`, `manager_cloud_backup_status`, `manager_cloud_backup_run` (X dvoufázově), `manager_backup_verify` (115), `manager_cloud_backup_verify` (115), `manager_db_restore` (115, D dvoufázově); test obnovy se soukromým klíčem je výjimka majitele přes lokální CLI |
| Generování | SEO texty, obrázek, odhad, výzkumy a jejich nastavení | `start_seo_generation`, `start_image_generation`, `generation_estimate`, `research_list`, `research_detail`, `research_settings` |
| Katalog/hledání | Hledání a načtení zdroje (produkty, výzkumy, pravidla, nástroje) | `search`, `fetch_resource` |
| Server | Health, audit MCP volání | `etsybrowser_health`, `etsybrowser_audit_list` |
| Nastavení/CSV | Print sizes, Etsy CSV export (state draft), fallback log, selektory | `print_sizes_get/update` (116), `csv_etsy_export` (116), `fallback_log_list` (116), `selectors_status` (116) |
| Rozhodování | Schválení/zamítnutí bran majitelem | **VÝJIMKA** — jen majitel v GUI, MCP zakládá jen žádosti |
| OAuth/tajemství | Získání Etsy tokenu, zápis klíčů a hesel | **VÝJIMKA** — interaktivní prohlížeč a lokální .env na notebooku |
| Recorder | Automatická detekce selektorů | **VÝJIMKA** — interaktivní prohlížeč; stav čte `selectors_status` (116) |
| Pending-sync | Seznam/uzavření reconciliačních záznamů (bod 107) | `manager_pending_sync_list/resolve` (115) |
| Přenos souborů | Upload do fronty/produktu/importů, download, náhledy, seznam souborů | `file_upload_begin/chunk/commit/abort` (117), `file_download` (117), `file_preview` (117), `file_list` (117); tajemství denylist, karanténa + SHA-256 |
| Vzdálená aktualizace | Aktualizace notebooku z origin/main, restart služeb, health | `etsybrowser_system_update` (118, X dvoufázově, ff-only, dirty tree odmítnut), `etsybrowser_system_update_status` (118) |
| Seed/demo data | Testovací ideje a sezónní seed v manageru | **VÝJIMKA** — vývojová/testovací data, ne provozní funkce |


## Autonomie (body 135–142)

| GUI routa | Funkce | MCP nástroj | Poznámka |
|---|---|---|---|
| `GET /manager/autonomy` | Politika, audit, pipeline, delivery, scheduler/watchdog, objednávky, QC, experimenty, FX | `manager_autonomy_policy_get`, `manager_pipeline_list`, `manager_delivery_list`, `manager_scheduler_status`, `manager_orders_list`, `manager_visual_qc_diagnostics`, `manager_experiment_list`, `manager_fx_usd_eur` | Přehled; živé Etsy čtení sekcí/inventory má vlastní R nástroje. |
| `POST /manager/autonomy/policy/propose` | Návrh politiky | `manager_autonomy_policy_propose` | Jen draft. |
| `POST /manager/autonomy/policy/{id}/activate` | Aktivace politiky | **VÝJIMKA majitele** | MCP aktivaci nemá. |
| `POST /manager/autonomy/policy/{id}/disable` | Vypnutí politiky | **VÝJIMKA majitele** | MCP vypnutí konkrétní verze nemá; kill switch zapnout umí. |
| `POST /manager/autonomy/kill-switch/engage` | Zapnutí kill switche | `manager_autonomy_kill_switch_engage` | Bezpečnostní pozastavení. |
| `POST /manager/autonomy/kill-switch/release` | Uvolnění kill switche | **VÝJIMKA majitele** | MCP release nemá. |
| `POST /manager/autonomy/scheduler/{task}/toggle` | Zapnutí/vypnutí úlohy | `manager_scheduler_set_enabled` | Výchozí vypnuté. |
