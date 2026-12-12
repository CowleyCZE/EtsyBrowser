# Návrh řídicí vrstvy — schéma, rozhraní, schvalování, bezpečnost

Datum: 12. prosince 2026
Body vyvoj.md: 8 (schéma databáze), 10 (rozhraní vrstev), 11 (schvalovací brány a režimy AI), 12 (bezpečnostní model).
Východiska: dokument systému AI Etsy Manager + EtsyBrowser v2.0, rozhodnutí majitele z 12. 12. 2026 (bod 7 SQLite, bod 9 hybridní úložiště se zálohami do cloudu včetně Google Drive, bod 13 Selenium jako omezený fallback).

Řídicí vrstva se přidává nad EtsyBrowser jako výkonné jádro. Databáze eviduje metadata a cesty; produktové soubory zůstávají ve stávajících složkách a neduplikují se. Žádné tajemství (klíče, tokeny, hesla) se do databáze ani do gitu neukládá.

## 1. Schéma databáze (bod 8)

Databáze: lokální SQLite, jeden soubor (výchozí `data/manager.db`, cesta konfigurovatelná). Migrace jsou verzované a před každou migrací se databáze zálohuje (bod 22). Každá tabulka má stabilní interní `id` (INTEGER PRIMARY KEY), časové razítko vytvoření a úpravy tam, kde to dává smysl. Údaje z externích zdrojů nesou zdroj, datum získání a označení typu informace (naměřený údaj / pozorování / výpočet / odhad / hypotéza / neznámé).

### 1.1 Tabulky ze specifikace (20)

| Tabulka | Účel a klíčová pole | Vazby |
| --- | --- | --- |
| `niches` | Mikro-niky: name, description, country, language, category, status, score, review_date | 1:N keywords, product_ideas, research_runs |
| `keywords` | Klíčová slova: term, language, country, category, search_volume, competition, source, period, measured_at, info_type | N:1 niches |
| `competitors` | Konkurenční obchody: shop_name, url, country, notes, checked_at | 1:N competitor_listings |
| `competitor_listings` | Snapshoty nabídek: url, title, price, currency, reviews_count, tags, snapshot_at, source | N:1 competitors, volitelně N:1 niches |
| `product_ideas` | Příležitosti: title, customer, problem, solution, package_contents, score_total, score_demand, score_competition, score_profit, score_trend, score_differentiation, score_effort, effort_estimate, risks, status | N:1 niches, 1:N products |
| `products` | Produkty: sku (UNIQUE), product_folder_path, idea_id, name, product_type, version, language, target_customer, production_status, completed_at | N:1 product_ideas, 1:N product_files, licenses_assets, listings |
| `product_files` | Soubory: file_name, file_type, path, size_bytes, version, quality_check, is_final | N:1 products |
| `licenses_assets` | Licence: source, author, license, proof_path, allowed_use, restrictions | N:1 products |
| `listings` | Nabídky: etsy_listing_id (UNIQUE, může být NULL pro draft bez ID), url, title, description, tags, language, price, currency, state, published_at, version | N:1 products, 1:N traffic_analytics, experiments, order_items |
| `prices_costs` | Náklady: cost_type, amount, currency, cost_date, source, is_recurring | N:1 products (volitelně N:1 listings) |
| `orders` | Objednávky: etsy_receipt_id (UNIQUE), order_date, currency, gross_amount, discounts, fees, refunds, net_income, import_source | 1:N order_items |
| `order_items` | Položky: quantity, unit_price, discount | N:1 orders, N:1 listings |
| `traffic_analytics` | Návštěvnost: period_start, period_end, visits, views, favorites, conversion_rate, traffic_source, source, imported_at | N:1 listings (NULL = celý obchod) |
| `campaigns` | Kampaně: platform, name, country, starts_at, ends_at, budget, url | N:1 products, 1:N content_items |
| `content_items` | Obsah: content_type, file_path, text, planned_at, published_at, results | N:1 campaigns |
| `experiments` | Experimenty: hypothesis, change_description, starts_at, ends_at, metrics_before, metrics_after, conclusion, decision | N:1 listings |
| `tasks` | Obchodní úkoly: title, description, owner, due_at, priority, status | N:1 products (volitelně) |
| `sources_observations` | Pozorování: source, url, data_type, value, observed_at, methodology, reliability, info_type | volné vazby přes entity_type/entity_id |
| `ai_recommendations` | Doporučení: area, recommendation, evidence, assumptions, confidence, info_type, approval_status, outcome | volné vazby přes entity_type/entity_id |
| `change_log` | Audit: actor, entity_type, entity_id, field, old_value, new_value, reason, approval_id, created_at | N:1 approvals (volitelně) |

### 1.2 Nové tabulky řídicí vrstvy (4)

| Tabulka | Účel a klíčová pole |
| --- | --- |
| `research_runs` | Běhy výzkumu napojené na uložené JSON výzkumy market_research: query, parameters, result_file_path, source, run_at; volitelná vazba na niku. |
| `jobs` | Zrcadlení správce úloh EtsyBrowser: job_type, status, started_at, finished_at, result, product_id, idea_id. |
| `approvals` | Schvalovací brány: approval_type (production / publication / price_change / deletion), entity_type, entity_id, requested_by, decided_by, decision, decided_at, note. |
| `fee_rates` | Sazby poplatků Etsy: fee_type, country, rate_percent, fixed_amount, currency, valid_from, valid_to, source. Žádná sazba není natvrdo v kódu. |

### 1.3 Klíčové vazby na EtsyBrowser

- `products.sku` je přirozený unikátní klíč (formát SP-YYMMDD-SEQ-TYPE) a `products.product_folder_path` ukazuje na existující složku produktu; import podle SKU je idempotentní.
- `listings.etsy_listing_id` váže záznam na skutečnou nabídku a brání duplicitním draftům.
- `research_runs.result_file_path` ukazuje na JSON výsledek výzkumu; databáze ho nekopíruje.
- `jobs` zrcadlí stav úloh výkonné vrstvy, aby šla výroba navázat na příležitost a schválení.

## 2. Rozhraní mezi řídicí a výkonnou vrstvou (bod 10)

### 2.1 Směr komunikace

- Řídicí vrstva čte produktové složky, `listing_data.json`, `sku_registry.json` a uložené výzkumy; zapisuje do databáze.
- Řídicí vrstva předává výkonné vrstvě zadání (téma, typ produktu, parametry, schválená příležitost), nikoli hotové soubory.
- Výkonná vrstva vrací výsledek úlohy přes stávající správu úloh (SKU, cesta ke složce, stav, případné Etsy ID draftu); řídicí vrstva výsledek zrcadlí do `jobs`, `products` a `listings`.

### 2.2 Pravidla idempotence a prevence duplicit

1. Import produktů: klíčem je SKU. Opakovaný import aktualizuje metadata, nevytváří duplicitní produkt a nikdy nemaže ani nepřesouvá soubory.
2. Import výzkumů: klíčem je cesta k souboru výsledku a datum běhu; opakování nevytvoří druhý záznam.
3. Import objednávek a návštěvnosti: klíčem je `etsy_receipt_id`, resp. kombinace listing + období + zdroj.
4. Vytvoření draftu: před voláním Etsy API se ověří, zda pro produkt už existuje listing s `etsy_listing_id`; pokud ano, nový draft se nevytváří a použije se existující.
5. Každá operace s obchodním dopadem prochází schvalovací bránou (kapitola 3) a zapisuje se do `change_log`.
6. Nesrovnalost mezi databází a složkou se hlásí majiteli v reportu; systém sám nic nemaže.

### 2.3 Stavy produktu

Nápad → Ve výzkumu → Schváleno → Ve výrobě → Kontrola kvality → Připraveno k listingu → Čeká na schválení → Publikováno → Optimalizace; dále Pozastaveno a Archivováno. Přechody Schváleno a Publikováno vyžadují záznam v `approvals`.

## 3. Schvalovací brány a režimy AI (bod 11)

| Brána | Kdy | Kdo rozhoduje |
| --- | --- | --- |
| Výroba | Před převodem příležitosti do výroby | Majitel |
| Publikace | Před aktivací draftu na Etsy | Majitel |
| Změna ceny | Před změnou ceny publikovaného listingu | Majitel |
| Mazání | Před smazáním draftu, listingu nebo produktu | Majitel |

- Výchozí režim AI je doporučovat a připravovat: AI čte evidovaná data, navrhuje, připravuje koncepty a úkoly, ale obchodně významné akce sama neprovádí.
- Provádět smí AI jen akce, které majitel výslovně povolí pro konkrétní typ úkonu; povolení se eviduje v `approvals`/`change_log` a lze je odvolat.
- Každé AI doporučení uvádí důvod, podklady, datum dat, míru jistoty a označení typu informace; ukládá se do `ai_recommendations`.
- AI nezaměňuje počet recenzí za počet prodejů a netvrdí, že zná interní prodeje či konverzi konkurence.
- Žádná obchodní akce bez brány: kódová cesta k publikaci, změně ceny a mazání musí ověřit existující schválení, jinak akci odmítne.
  Stav implementace (12. 12. 2026, vylepšení 1–3): brány vynucují
  funkce `manager/`, GUI (aktivace přes `assert_can_publish`
  s mapováním složky na listing v DB, mazání evidovaného produktu
  přes schválení deletion, schvalovací akce na `/manager/approvals`)
  i přímé API cesty v `automation/etsy_api.py` (aktivace, mazání
  draftu, změna ceny, draft evidovaného produktu; neevidovaná
  položka s varováním, nečitelná databáze blokuje). Schválení platí
  30 dní a je jednorázové. Selenium uploader s
  `publish_listings: true` mimo GUI bránu technicky neověřuje; tento
  návrh tedy není zárukou pro všechny cesty a takové použití bez
  potvrzení majitele zakazují pravidla projektu.

## 4. Bezpečnostní model (bod 12)

- Tajemství (API klíče, OAuth tokeny, hesla) patří výhradně do lokálního prostředí (`.env`, `oauth/.env`, soubor tokenů) mimo git i mimo databázi řídicí vrstvy. Schéma databáze neobsahuje žádné pole pro klíče ani tokeny — ověřeno revizí kapitoly 1 tohoto návrhu.
- `.gitignore` kryje `.env*` (kromě `.env.example`), OAuth tokeny a lokální data skladu; audit repozitáře řeší bod 21.
- Nejmenší nutná oprávnění pro Etsy API a další služby; AI nemá přístup k platebním údajům ani heslům.
- Zákaznické údaje se ukládají jen v nezbytném rozsahu; objednávky evidují částky a vazbu na listing, ne osobní údaje kupujících nad rámec potřeby.
- Veřejná konkurenční data jsou oddělená od interních obchodních dat; každá významná změna má záznam v `change_log` (kdo, co, kdy, proč, s jakým schválením).
- Zálohy: databáze i produktové soubory se zálohují do cloudu (Google Drive, případně OneDrive dle bodu 9); před každou migrací databáze vzniká záloha a obnova se ověřuje testem (body 19, 28).
- Primární cesta na Etsy je oficiální API; Selenium je omezený fallback s plánem útlumu (bod 13, etapa 7).
- Otevřené body 14 a 15 (zneplatnění uniklého klíče, rotace přístupů) majitel odložil; do jejich uzavření se dotčené přístupy považují za kompromitované a živé generování ani publikace se na nich nestaví.
