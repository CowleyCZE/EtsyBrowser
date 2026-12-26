# Datový slovník řídicí vrstvy (bod 72)
Stav k 24. 12. 2026. Slovník odpovídá skutečnému schématu v `manager/db.py` (migrace v1–v14; v8 vazby listingů, v9 licenční assety a files_uploaded z bodu 96, v10 snapshot návštěvnosti z bodu 123, v11 evidence přímého generování z bodu 125, v12 dávky kandidátů a retence z bodu 126, v13 kvótový ledger Cloudflare z bodu 128, v14 denní API snapshoty listingů z bodu 133); návrh bodu 8 je v `docs/navrh-ridici-vrstvy.md`. Databáze je lokální SQLite `data/manager.db` (přepis `MANAGER_DB_PATH`). Produktové soubory zůstávají ve skladu, databáze eviduje metadata a cesty. Schéma neobsahuje pole pro klíče, tokeny ani hesla.
## Typy informací
| `info_type` | Význam | Pravidlo |
|---|---|---|
| `measured` | naměřený údaj | musí mít zdroj a datum měření |
| `observation` | pozorování | uvést zdroj a datum pozorování |
| `calculation` | výpočet | uvést vstupy/předpoklady |
| `estimate` | odhad | nesmí se prezentovat jako měření |
| `hypothesis` | hypotéza | bez podkladů je doporučení vždy hypotéza |
| `unknown` | neznámé | chybějící data se nevymýšlejí; skóre může být `NULL` |
Recenze konkurence nejsou prodeje a interní prodeje/konverze konkurence nejsou známé. Tržní cena z pozorování a interní doporučená cena z nákladů/marže se vedou odděleně.
## Tabulky (32)
### `ai_recommendations`
Zdroj plnění: AI doporučení s podklady, předpoklady a jistotou.
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `entity_type` | TEXT | ne | — |
| `entity_id` | INTEGER | ne | — |
| `area` | TEXT | ne | — |
| `recommendation` | TEXT | ano | — |
| `evidence` | TEXT | ne | — |
| `assumptions` | TEXT | ne | — |
| `confidence` | REAL | ne | — |
| `info_type` | TEXT | ano | výchozí 'hypothesis'; typ informace, viz výše |
| `approval_status` | TEXT | ano | výchozí 'pending' |
| `outcome` | TEXT | ne | — |
| `created_at` | TEXT | ano | výchozí datetime('now') |
| `updated_at` | TEXT | ano | výchozí datetime('now') |

### `approvals`
Zdroj plnění: žádosti a rozhodnutí schvalovacích bran (`manager.audit`).
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `approval_type` | TEXT | ano | — |
| `entity_type` | TEXT | ano | — |
| `entity_id` | INTEGER | ano | — |
| `requested_by` | TEXT | ne | — |
| `decided_by` | TEXT | ne | — |
| `decision` | TEXT | ano | výchozí 'pending' |
| `decided_at` | TEXT | ne | — |
| `note` | TEXT | ne | — |
| `created_at` | TEXT | ano | výchozí datetime('now') |
| `expires_at` | TEXT | ne | platnost schválení (rozhodnutí + 30 dní, v7) |
| `consumed_at` | TEXT | ne | spotřebování provedenou akcí (v7) |

### `campaigns`
Zdroj plnění: marketingové kampaně (`manager.planning.create_campaign`).
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `product_id` | INTEGER | ne | → products.id |
| `platform` | TEXT | ano | — |
| `name` | TEXT | ne | — |
| `country` | TEXT | ne | — |
| `starts_at` | TEXT | ne | — |
| `ends_at` | TEXT | ne | — |
| `budget` | REAL | ne | — |
| `url` | TEXT | ne | — |
| `created_at` | TEXT | ano | výchozí datetime('now') |
| `updated_at` | TEXT | ano | výchozí datetime('now') |
| `listing_id` | INTEGER | ne | → listings.id |

### `change_log`
Zdroj plnění: audit významných změn (`manager.audit.log_change`).
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `actor` | TEXT | ne | — |
| `entity_type` | TEXT | ano | — |
| `entity_id` | INTEGER | ano | — |
| `field` | TEXT | ne | — |
| `old_value` | TEXT | ne | — |
| `new_value` | TEXT | ne | — |
| `reason` | TEXT | ne | — |
| `approval_id` | INTEGER | ne | → approvals.id |
| `created_at` | TEXT | ano | výchozí datetime('now') |

### `checklist_items`
Zdroj plnění: položky výrobních checklistů s evidencí splnění.
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `checklist_id` | INTEGER | ano | → production_checklists.id |
| `item_key` | TEXT | ano | — |
| `label` | TEXT | ano | — |
| `required` | INTEGER | ano | výchozí 1 |
| `done` | INTEGER | ano | výchozí 0 |
| `evidence` | TEXT | ne | — |
| `checked_by` | TEXT | ne | — |
| `checked_at` | TEXT | ne | — |

### `competitor_listings`
Zdroj plnění: pozorování listingů konkurence ze snapshotů; recenze nejsou prodeje.
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `competitor_id` | INTEGER | ne | → competitors.id |
| `niche_id` | INTEGER | ne | → niches.id |
| `url` | TEXT | ne | — |
| `title` | TEXT | ne | — |
| `price` | REAL | ne | — |
| `currency` | TEXT | ne | — |
| `reviews_count` | INTEGER | ne | — |
| `tags` | TEXT | ne | — |
| `snapshot_at` | TEXT | ano | — |
| `source` | TEXT | ne | — |
| `info_type` | TEXT | ano | výchozí 'observation'; typ informace, viz výše |
| `created_at` | TEXT | ano | výchozí datetime('now') |

### `competitors`
Zdroj plnění: import snapshotů konkurence (`import_competitor_snapshots`).
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `shop_name` | TEXT | ano | — |
| `url` | TEXT | ne | — |
| `country` | TEXT | ne | — |
| `notes` | TEXT | ne | — |
| `checked_at` | TEXT | ne | — |
| `created_at` | TEXT | ano | výchozí datetime('now') |
| `updated_at` | TEXT | ano | výchozí datetime('now') |

### `content_items`
Zdroj plnění: plán obsahu a měřené výsledky (`plan_content`, `record_content_results`).
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `campaign_id` | INTEGER | ne | → campaigns.id |
| `content_type` | TEXT | ne | — |
| `file_path` | TEXT | ne | — |
| `text` | TEXT | ne | — |
| `planned_at` | TEXT | ne | — |
| `published_at` | TEXT | ne | — |
| `results` | TEXT | ne | — |
| `created_at` | TEXT | ano | výchozí datetime('now') |
| `updated_at` | TEXT | ano | výchozí datetime('now') |
| `listing_id` | INTEGER | ne | → listings.id |
| `channel` | TEXT | ne | — |
| `status` | TEXT | ano | výchozí 'planned' |
| `clicks` | INTEGER | ne | — |
| `visits` | INTEGER | ne | — |
| `favorites` | INTEGER | ne | — |
| `orders_count` | INTEGER | ne | — |
| `results_source` | TEXT | ne | — |
| `measured_at` | TEXT | ne | — |

### `experiments`
Zdroj plnění: experimenty s hypotézou, baseline a závěrem (`manager.planning`).
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `listing_id` | INTEGER | ne | → listings.id |
| `hypothesis` | TEXT | ano | — |
| `change_description` | TEXT | ne | — |
| `starts_at` | TEXT | ne | — |
| `ends_at` | TEXT | ne | — |
| `metrics_before` | TEXT | ne | — |
| `metrics_after` | TEXT | ne | — |
| `conclusion` | TEXT | ne | — |
| `decision` | TEXT | ne | — |
| `created_at` | TEXT | ano | výchozí datetime('now') |
| `updated_at` | TEXT | ano | výchozí datetime('now') |
| `status` | TEXT | ano | výchozí 'planned' |

### `fee_rates`
Zdroj plnění: potvrzené sazby poplatků se zdrojem; CZ seed `seed_confirmed_fee_rates_cz` / MCP `manager_fee_rates_seed_cz` (bod 132, dry-run, audit, konflikt bez přepsání ruční sazby).
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `fee_type` | TEXT | ano | — |
| `country` | TEXT | ne | — |
| `rate_percent` | REAL | ne | — |
| `fixed_amount` | REAL | ne | — |
| `currency` | TEXT | ano | výchozí 'EUR' |
| `valid_from` | TEXT | ano | — |
| `valid_to` | TEXT | ne | — |
| `source` | TEXT | ne | — |
| `created_at` | TEXT | ano | výchozí datetime('now') |

### `jobs`
Zdroj plnění: úlohy řídicí vrstvy (výroba apod.).
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `product_id` | INTEGER | ne | → products.id |
| `idea_id` | INTEGER | ne | → product_ideas.id |
| `job_type` | TEXT | ano | — |
| `status` | TEXT | ano | výchozí 'pending' |
| `started_at` | TEXT | ne | — |
| `finished_at` | TEXT | ne | — |
| `result` | TEXT | ne | — |
| `created_at` | TEXT | ano | výchozí datetime('now') |
| `updated_at` | TEXT | ano | výchozí datetime('now') |

### `generation_batches`
Zdroj plnění: dávky kandidátů přímého generování (`manager.generation_evidence`, v12 bod 126).
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `product_id` | INTEGER | ano | → products.id |
| `title` / `theme` | TEXT | ano/ne | název a téma dávky |
| `original_prompt` / `submitted_prompt` | TEXT | ano | původní a přesně odeslaný prompt dávky |
| `negative_prompt` | TEXT | ne | negativní prompt |
| `requested_count` | INTEGER | ano | 1–24, výchozí 8 |
| `retention_days` | INTEGER | ano | 0–365, výchozí 14 |
| `status` | TEXT | ano | collecting/awaiting_selection/selected/closed |
| `created_by` | TEXT | ano | owner/muse/system |
| `selection_completed_at` / `closed_at` | TEXT | ne | čas výběru/uzavření |
| `idempotency_key` | TEXT | ne | jedinečný klíč založení dávky |
| `created_at` / `updated_at` | TEXT | ano | výchozí datetime('now') |

### `generation_candidates`
Zdroj plnění: evidence kandidátů přímého generování (`manager.generation_evidence`, v11 bod 125; dávka/retence v12 bod 126).
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `run_id` | INTEGER | ano | → generation_runs.id |
| `product_id` | INTEGER | ne | → products.id |
| `batch_id` / `batch_position` | INTEGER | ne | → generation_batches.id a pozice 1–24 (v12) |
| `file_path` | TEXT | ano | soubor kandidáta |
| `sha256` | TEXT | ano | SHA-256 kandidáta; jedinečné v rámci běhu |
| `image_format` | TEXT | ne | PNG/JPEG/WebP |
| `width` / `height` | INTEGER | ne | skutečné rozměry |
| `size_bytes` | INTEGER | ne | velikost souboru |
| `status` | TEXT | ano | pending/selected/rejected/deleted |
| `checks_json` | TEXT | ano | brand/character/text/similarity kontroly |
| `checks_by` / `checks_at` | TEXT | ne | kdo a kdy kontroly zapsal (v12) |
| `selection_note` | TEXT | ne | poznámka výběru nebo důvod zamítnutí |
| `edits_note` | TEXT | ne | požadované lokální úpravy |
| `selected_by` / `selected_at` | TEXT | ne | výběr majitele |
| `decision_at` | TEXT | ne | čas výběru/zamítnutí majitelem (v12) |
| `deleted_at` / `deletion_reason` | TEXT | ne | retenční smazání souboru (v12) |
| `composition_json` | TEXT | ano | kompozice a požadované assety |
| `created_at` / `updated_at` | TEXT | ano | výchozí datetime('now') |

### `generation_runs`
Zdroj plnění: evidence běhů přímého generování (`manager.generation_evidence`, v11 bod 125; dávka v12 bod 126).
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `product_id` | INTEGER | ne | → products.id |
| `batch_id` / `batch_position` | INTEGER | ne | → generation_batches.id a pozice 1–24 (v12) |
| `quota_ledger_id` | INTEGER | ne | → generation_quota_ledger.id; brání dvojímu započítání kvóty (v13) |
| `provider` / `provider_id` | TEXT | ano | poskytovatel z registru modelu |
| `model_id` | TEXT | ano | přesné ID povoleného modelu |
| `registry_version` | INTEGER | ano | verze registru bodu 124 |
| `license_name` / `license_url` | TEXT | ano | licence modelu |
| `model_card_url` | TEXT | ano | model card |
| `provider_terms_url` / `provider_data_usage_url` | TEXT | ano | podmínky poskytovatele |
| `terms_verified_on` | TEXT | ano | datum ověření podmínek |
| `original_prompt` / `submitted_prompt` | TEXT | ano | původní a přesně odeslaný prompt |
| `negative_prompt` | TEXT | ne | negativní prompt, je-li evidovaný |
| `seed` | INTEGER | ano | seed generování |
| `guidance` | REAL | ne | guidance, je-li použitá |
| `steps` | INTEGER | ano | pevné kroky modelu |
| `width` / `height` | INTEGER | ano | požadované rozměry |
| `estimated_neurons` | REAL | ano | odhad spotřeby |
| `actual_neurons` | REAL | ne | skutečná spotřeba, je-li známá |
| `status` | TEXT | ano | planned/running/succeeded/failed |
| `generated_at` | TEXT | ne | čas generování UTC |
| `error_code` / `error_message` | TEXT | ne | sanitizovaná chyba |
| `idempotency_key` | TEXT | ne | jedinečný klíč zápisu běhu |
| `created_at` / `updated_at` | TEXT | ano | výchozí datetime('now') |

### `generation_quota_ledger`
Zdroj plnění: atomická rezervace a uzavření Cloudflare generování
(`manager.cloudflare_quota`, v13 bod 128). Tabulka neobsahuje
Account ID ani API token.

| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `provider_id` / `model_id` | TEXT | ano | povolený poskytovatel a přesný model z registru |
| `quota_date` | TEXT | ano | UTC den kvóty, reset o půlnoci UTC |
| `status` | TEXT | ano | reserved/committed/partial/released/expired/failed/failed_unknown |
| `batch_id` / `product_id` | INTEGER | ne | → generation_batches.id / products.id |
| `image_count` / `width` / `height` | INTEGER | ano | rozsah rezervace |
| `estimated_neurons` | REAL | ano | odhad před generováním |
| `actual_neurons` | REAL | ne | skutečná spotřeba, je-li známá |
| `charged_neurons` | REAL | ano | konzervativně započítané neurony proti internímu stropu |
| `actor` | TEXT | ano | owner/muse/system |
| `idempotency_key` | TEXT | ne | jedinečný klíč rezervace |
| `error_code` / `error_message` | TEXT | ne | sanitizovaná chyba bez tajemství |
| `reserved_at` / `expires_at` | TEXT | ano | čas rezervace a expirace UTC |
| `generation_started_at` / `completed_at` | TEXT | ne | zahájení síťového generování a uzavření UTC |
| `created_at` / `updated_at` | TEXT | ano | výchozí datetime('now') |

### `keywords`
Zdroj plnění: evidence klíčových slov (`add_keyword`); měření jen se zdrojem a datem.
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `niche_id` | INTEGER | ne | → niches.id |
| `term` | TEXT | ano | — |
| `language` | TEXT | ne | — |
| `country` | TEXT | ne | — |
| `category` | TEXT | ne | — |
| `search_volume` | REAL | ne | — |
| `competition` | REAL | ne | — |
| `source` | TEXT | ne | — |
| `period` | TEXT | ne | — |
| `measured_at` | TEXT | ne | — |
| `info_type` | TEXT | ano | výchozí 'unknown'; typ informace, viz výše |
| `created_at` | TEXT | ano | výchozí datetime('now') |
| `updated_at` | TEXT | ano | výchozí datetime('now') |

### `licenses_assets`
Zdroj plnění: licenční evidence (`manager.product_types.add_license_evidence`).
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `product_id` | INTEGER | ano | → products.id |
| `source` | TEXT | ne | — |
| `author` | TEXT | ne | — |
| `license` | TEXT | ne | — |
| `proof_path` | TEXT | ne | — |
| `allowed_use` | TEXT | ne | jen povolené hodnoty komerčního prodeje (bod 96) |
| `covered_assets` | TEXT | ne | JSON seznam assetů krytých dokladem (migrace v9, bod 96); prázdné = doklad nic nekryje |
| `restrictions` | TEXT | ne | — |
| `asset_kind` | TEXT | ne | generated_image/font/upscaler/mockup/other (v11, bod 125) |
| `covered_sha256` | TEXT | ne | JSON seznam SHA-256 krytých dokladem (v11, bod 125) |
| `license_url` | TEXT | ne | URL licence (v11, bod 125) |
| `verified_on` | TEXT | ne | datum ověření licence/podmínek (v11, bod 125) |
| `evidence_key` | TEXT | ne | jedinečný klíč automatického záznamu (v11, bod 125) |
| `generation_run_id` | INTEGER | ne | → generation_runs.id (v11, bod 125) |
| `generation_candidate_id` | INTEGER | ne | → generation_candidates.id (v11, bod 125) |
| `created_at` | TEXT | ano | výchozí datetime('now') |
| `updated_at` | TEXT | ano | výchozí datetime('now') |

### `listing_localizations`
Zdroj plnění: lokalizace listingů s lidskou kontrolou.
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `listing_id` | INTEGER | ano | → listings.id |
| `language` | TEXT | ano | — |
| `title` | TEXT | ne | — |
| `description` | TEXT | ne | — |
| `tags` | TEXT | ne | — |
| `status` | TEXT | ano | výchozí 'draft' |
| `demand_evidence` | TEXT | ne | — |
| `economics_note` | TEXT | ne | — |
| `reviewed_by` | TEXT | ne | — |
| `reviewed_at` | TEXT | ne | — |
| `created_at` | TEXT | ano | výchozí datetime('now') |
| `updated_at` | TEXT | ano | výchozí datetime('now') |

### `listing_versions`
Zdroj plnění: historie verzí listingů a návrat na verzi.
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `listing_id` | INTEGER | ano | → listings.id |
| `version` | INTEGER | ano | — |
| `title` | TEXT | ne | — |
| `description` | TEXT | ne | — |
| `tags` | TEXT | ne | — |
| `price` | REAL | ne | — |
| `currency` | TEXT | ne | — |
| `language` | TEXT | ne | — |
| `change_reason` | TEXT | ne | — |
| `created_by` | TEXT | ne | — |
| `created_at` | TEXT | ano | výchozí datetime('now') |

### `listings`
Zdroj plnění: import `listing_data.json`, synchronizace/API evidence, lokální změny přes brány.
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `product_id` | INTEGER | ano | → products.id |
| `etsy_listing_id` | INTEGER | ne | jedinečné; z metadat je neověřené, dokud ho nepotvrdí sync/API |
| `url` | TEXT | ne | jen u ověřené vazby; z neověřeného ID se neprezentuje |
| `link_verified_at` | TEXT | ne | kdy vazbu potvrdila synchronizace s Etsy nebo vytvoření draftu přes API (migrace v8) |
| `link_source` | TEXT | ne | metadata_import (neověřeno) / etsy_sync / api_upload |
| `title` | TEXT | ne | — |
| `description` | TEXT | ne | — |
| `tags` | TEXT | ne | — |
| `language` | TEXT | ne | — |
| `price` | REAL | ne | — |
| `currency` | TEXT | ne | — |
| `state` | TEXT | ano | výchozí 'draft' |
| `files_uploaded` | INTEGER | ne | 1 = digitální soubory nahrané na Etsy, 0/NULL = ne/nezjištěno, publikace blokuje (migrace v9, bod 96) |
| `published_at` | TEXT | ne | — |
| `version` | INTEGER | ano | výchozí 1 |
| `created_at` | TEXT | ano | výchozí datetime('now') |
| `updated_at` | TEXT | ano | výchozí datetime('now') |

### `niches`
Zdroj plnění: ruční/API evidence mikro-nik (`manager.opportunities.add_niche`).
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `name` | TEXT | ano | — |
| `description` | TEXT | ne | — |
| `country` | TEXT | ne | — |
| `language` | TEXT | ne | — |
| `category` | TEXT | ne | — |
| `status` | TEXT | ano | výchozí 'active' |
| `score` | REAL | ne | — |
| `review_date` | TEXT | ne | — |
| `created_at` | TEXT | ano | výchozí datetime('now') |
| `updated_at` | TEXT | ano | výchozí datetime('now') |

### `order_items`
Zdroj plnění: položky importovaných objednávek.
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `order_id` | INTEGER | ano | → orders.id |
| `listing_id` | INTEGER | ne | → listings.id |
| `quantity` | INTEGER | ano | výchozí 1 |
| `unit_price` | REAL | ne | — |
| `discount` | REAL | ne | — |
| `created_at` | TEXT | ano | výchozí datetime('now') |
| `title` | TEXT | ne | — |
| `external_key` | TEXT | ne | — |

### `orders`
Zdroj plnění: import objednávek z exportu/API dat (`manager.analytics.import_orders[_csv]`).
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `etsy_receipt_id` | INTEGER | ne | — |
| `order_date` | TEXT | ne | — |
| `currency` | TEXT | ne | — |
| `gross_amount` | REAL | ne | — |
| `discounts` | REAL | ne | — |
| `fees` | REAL | ne | — |
| `refunds` | REAL | ne | — |
| `net_income` | REAL | ne | — |
| `import_source` | TEXT | ne | — |
| `created_at` | TEXT | ano | výchozí datetime('now') |
| `updated_at` | TEXT | ano | výchozí datetime('now') |

### `prices_costs`
Zdroj plnění: evidence nákladů (`manager.pricing.add_cost`).
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `product_id` | INTEGER | ne | → products.id |
| `listing_id` | INTEGER | ne | → listings.id |
| `cost_type` | TEXT | ano | — |
| `amount` | REAL | ano | — |
| `currency` | TEXT | ano | výchozí 'EUR' |
| `cost_date` | TEXT | ne | — |
| `source` | TEXT | ne | — |
| `is_recurring` | INTEGER | ano | výchozí 0 |
| `created_at` | TEXT | ano | výchozí datetime('now') |
| `recurrence_period` | TEXT | ne | — |
| `note` | TEXT | ne | — |

### `product_files`
Zdroj plnění: sken souborů produktových složek (`import_product_files`).
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `product_id` | INTEGER | ano | → products.id |
| `file_name` | TEXT | ano | — |
| `file_type` | TEXT | ne | — |
| `path` | TEXT | ano | — |
| `size_bytes` | INTEGER | ne | — |
| `version` | TEXT | ne | — |
| `quality_check` | TEXT | ne | — |
| `is_final` | INTEGER | ano | výchozí 0 |
| `created_at` | TEXT | ano | výchozí datetime('now') |
| `updated_at` | TEXT | ano | výchozí datetime('now') |
| `sha256` | TEXT | ne | SHA-256 finálních/marketingových/master souborů (v11, bod 125) |

### `product_ideas`
Zdroj plnění: fronta příležitostí a skórování (`create_idea`, `score_idea`, seed testovacích produktů).
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `niche_id` | INTEGER | ne | → niches.id |
| `title` | TEXT | ano | — |
| `customer` | TEXT | ne | — |
| `problem` | TEXT | ne | — |
| `solution` | TEXT | ne | — |
| `package_contents` | TEXT | ne | — |
| `score_total` | REAL | ne | — |
| `score_demand` | REAL | ne | — |
| `score_competition` | REAL | ne | — |
| `score_profit` | REAL | ne | — |
| `score_trend` | REAL | ne | — |
| `score_differentiation` | REAL | ne | — |
| `score_effort` | REAL | ne | — |
| `effort_estimate` | TEXT | ne | — |
| `risks` | TEXT | ne | — |
| `status` | TEXT | ano | výchozí 'idea' |
| `created_at` | TEXT | ano | výchozí datetime('now') |
| `updated_at` | TEXT | ano | výchozí datetime('now') |
| `score_evidence` | TEXT | ne | — |
| `score_unknown` | TEXT | ne | — |

### `production_checklists`
Zdroj plnění: checklisty nových typů produktů (`manager.product_types`).
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `product_id` | INTEGER | ano | → products.id |
| `product_type` | TEXT | ano | — |
| `status` | TEXT | ano | výchozí 'in_progress' |
| `access_url` | TEXT | ne | — |
| `access_ok` | INTEGER | ne | — |
| `access_checked_at` | TEXT | ne | — |
| `access_note` | TEXT | ne | — |
| `created_at` | TEXT | ano | výchozí datetime('now') |
| `updated_at` | TEXT | ano | výchozí datetime('now') |

### `products`
Zdroj plnění: import složek skladu podle SKU (`import_products`) / evidence produktu.
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `sku` | TEXT | ano | — |
| `product_folder_path` | TEXT | ne | — |
| `idea_id` | INTEGER | ne | → product_ideas.id |
| `name` | TEXT | ne | — |
| `product_type` | TEXT | ne | — |
| `version` | TEXT | ne | — |
| `language` | TEXT | ne | — |
| `target_customer` | TEXT | ne | — |
| `production_status` | TEXT | ano | výchozí 'idea' |
| `completed_at` | TEXT | ne | — |
| `created_at` | TEXT | ano | výchozí datetime('now') |
| `updated_at` | TEXT | ano | výchozí datetime('now') |
| `evidence_profile` | TEXT | ano | legacy/direct_generation (v11, bod 125) |

### `research_runs`
Zdroj plnění: import uložených výzkumů (`import_research_runs`) a ruční
rešerše Gemini Deep Research (`manager.gemini_research`, bod 144) se
`source='gemini_deep_research'`; u nich je v `parameters` JSON celý text
zprávy, URL zdrojů (`source_urls`, případně `sources_missing`),
`content_sha256` a šablona/trh/jazyk, `result_file_path` je
`gemini_deep_research:<sha256>` (idempotence importu) a `run_at` datum
rešerše. Postup: [gemini-deep-research.md](./gemini-deep-research.md).
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `niche_id` | INTEGER | ne | → niches.id |
| `query` | TEXT | ne | — |
| `parameters` | TEXT | ne | — |
| `result_file_path` | TEXT | ne | — |
| `source` | TEXT | ne | — |
| `run_at` | TEXT | ne | — |
| `created_at` | TEXT | ano | výchozí datetime('now') |

### `schema_migrations`
Zdroj plnění: verzované migrace schématu (`manager.db.migrate`).
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `version` | INTEGER | ano | primární klíč |
| `applied_at` | TEXT | ano | výchozí datetime('now') |

### `seasonal_events`
Zdroj plnění: sezónní kalendář (`seed_seasonal_events`, `add_seasonal_event`).
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `name` | TEXT | ano | — |
| `country` | TEXT | ano | — |
| `event_date` | TEXT | ano | — |
| `category` | TEXT | ne | — |
| `lead_days_production` | INTEGER | ano | výchozí 45 |
| `lead_days_publish` | INTEGER | ano | výchozí 30 |
| `source` | TEXT | ne | — |
| `info_type` | TEXT | ano | výchozí 'observation'; typ informace, viz výše |
| `notes` | TEXT | ne | — |
| `created_at` | TEXT | ano | výchozí datetime('now') |

### `sources_observations`
Zdroj plnění: zdroje a pozorování s metodikou a spolehlivostí.
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `entity_type` | TEXT | ne | — |
| `entity_id` | INTEGER | ne | — |
| `source` | TEXT | ne | — |
| `url` | TEXT | ne | — |
| `data_type` | TEXT | ne | — |
| `value` | TEXT | ne | — |
| `observed_at` | TEXT | ne | — |
| `methodology` | TEXT | ne | — |
| `reliability` | TEXT | ne | — |
| `info_type` | TEXT | ano | výchozí 'observation'; typ informace, viz výše |
| `created_at` | TEXT | ano | výchozí datetime('now') |

### `tasks`
Zdroj plnění: úlohy řídicí vrstvy (např. úloha výroby po schválení).
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `product_id` | INTEGER | ne | → products.id |
| `title` | TEXT | ano | — |
| `description` | TEXT | ne | — |
| `owner` | TEXT | ne | — |
| `due_at` | TEXT | ne | — |
| `priority` | TEXT | ano | výchozí 'P2' |
| `status` | TEXT | ano | výchozí 'open' |
| `created_at` | TEXT | ano | výchozí datetime('now') |
| `updated_at` | TEXT | ano | výchozí datetime('now') |

### `traffic_analytics`
Zdroj plnění: snapshot návštěvnosti z Etsy Stats (`import_traffic[_csv]`, bod 123). Stats nemá CSV export návštěvnosti; celek, zdroje, listingy a fráze jsou samostatné dimenze a dashboard je nesčítá dohromady. Postup je v `docs/navstevnost-analytika.md`.
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `listing_id` | INTEGER | ne | → listings.id |
| `period_start` | TEXT | ano | — |
| `period_end` | TEXT | ano | — |
| `visits` | INTEGER | ne | — |
| `views` | INTEGER | ne | — |
| `favorites` | INTEGER | ne | — |
| `conversion_rate` | REAL | ne | — |
| `traffic_source` | TEXT | ano | výchozí ''; normalizovaný zdroj návštěvnosti |
| `source` | TEXT | ne | zdroj dat importu, např. shop_manager_stats_snapshot |
| `imported_at` | TEXT | ano | výchozí datetime('now') |
| `dimension` | TEXT | ano | shop_total / traffic_source / listing / listing_source / search_term (v10) |
| `etsy_listing_id` | INTEGER | ne | Etsy ID snapshotu i bez lokální vazby (v10) |
| `listing_title` | TEXT | ne | titul listingu ze Stats, vč. expirovaného (v10) |
| `listing_state` | TEXT | ne | stav listingu ze Stats (v10) |
| `search_term` | TEXT | ne | vyhledávací fráze (v10) |
| `orders_count` | INTEGER | ne | agregované objednávky ze Stats, ne detailní orders (v10) |
| `revenue_amount` | REAL | ne | agregovaná revenue ze Stats (v10) |
| `revenue_currency` | TEXT | ne | měna revenue_amount (v10) |

### `listing_api_snapshots`
Zdroj plnění: read-only sběr aktivních listingů z Etsy API (bod 133). Kumulativní `views`/`num_favorers` nejsou Etsy Stats visits a dashboard je vede v samostatné sekci `api_snapshots`.
| Pole | Typ | Povinné | Vazba / poznámka |
|---|---|---|---|
| `id` | INTEGER | ano | primární klíč |
| `listing_id` | INTEGER | ne | → listings.id, je-li listing evidovaný |
| `etsy_listing_id` | INTEGER | ano | kladné Etsy ID |
| `snapshot_date` | TEXT | ano | UTC den YYYY-MM-DD |
| `captured_at` | TEXT | ano | čas zachycení v UTC |
| `views` | INTEGER | ne | kumulativní čítač; NULL = neznámé |
| `num_favorers` | INTEGER | ne | kumulativní čítač; NULL = neznámé |
| `state` | TEXT | ano | jen `active` |
| `source` | TEXT | ano | výchozí `etsy_api` |
| `title` | TEXT | ne | titul z API, je-li vrácený |
| `created_at` | TEXT | ano | výchozí datetime('now') |
| `updated_at` | TEXT | ano | výchozí datetime('now') |

## Klíčové vazby a jedinečnost
- `products.sku` je jedinečné; produkt váže složku skladu, nápad, soubory, licence a listingy.
- `listings.etsy_listing_id` je jedinečné (prevence duplicitních draftů), listing patří produktu.
- `product_files` je jedinečné podle `(product_id, path)`; `research_runs` podle `(result_file_path, run_at)`.
- `traffic_analytics` je jedinečné podle dimenze, listingu/Etsy ID/titulu, období, zdroje dat, zdroje návštěvnosti a fráze; `order_items.external_key` je jedinečný, je-li vyplněn.
- `generation_candidates` je jedinečné podle `(run_id, sha256)`; `generation_runs.idempotency_key` a `licenses_assets.evidence_key` jsou jedinečné, jsou-li vyplněné (v11, bod 125). Pozice běhu i kandidáta je jedinečná v rámci dávky a `generation_batches.idempotency_key` je jedinečný, je-li vyplněn (v12, bod 126). `generation_quota_ledger.idempotency_key` je jedinečný, je-li vyplněn (v13, bod 128). `listing_api_snapshots` je jedinečné podle `(etsy_listing_id, snapshot_date)` (v14, bod 133).
- `approvals` povoluje jen typy `production`, `publication`, `price_change`, `deletion` a rozhodnutí `pending`/`approved`/`rejected`; schválení platí 30 dní (`expires_at`) a je jednorázové (`consumed_at`).
- Migrace v7 přidává CHECK constrainty (nezáporné ceny/skóre/metriky, rozsahy skóre a jistoty, `valid_to >= valid_from`, období) a unikátní indexy identity klíčových slov, nik, příležitostí, sazeb, návštěvnosti (včetně NULL listingu), výzkumů a snapshotů konkurence.
- Checklist je jedinečný podle `(product_id, product_type)`, lokalizace podle `(listing_id, language)`, verze listingu podle `(listing_id, version)`, sezónní událost podle `(name, country, event_date)`.


## Tabulky autonomie a provozu v15 (body 135–142)

- `autonomy_policies` — verzované návrhy/aktivní politika, limity JSON, aktivátor a expirace.
- `autonomy_decisions` — audit allow/deny/needs_owner s verzí politiky, sanitizovanými vstupy a hashem.
- `autonomy_state` — singleton globálního kill switche; chybějící řádek = fail-closed.
- `pipeline_runs`, `pipeline_steps` — resumable běhy, checkpointy, pokusy, retry/dead-letter/needs_owner.
- `delivery_uploads` — Drive delivery ZIP, SHA-256, remote cesta, file ID, URL, sdílení a ověření.
- `scheduled_tasks`, `scheduled_task_runs`, `watchdog_events` — plán, historie běhů a deduplikované výjimky.
- `etsy_receipts`, `etsy_receipt_transactions`, `etsy_reviews`, `order_issues` — sanitizované objednávky/recenze a problémy bez odesílání odpovědí.
- `listing_experiments` — baseline/návrh/aplikace/vyhodnocení/rollback experimentů v politice.
- `fx_rates`, `listing_media_operations` — evidence kurzu USD/EUR a mediálních operací listingu.
