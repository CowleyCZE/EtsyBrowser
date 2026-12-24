# Návštěvnost a analytika Etsy Stats

Bod 123. Ověřeno 22. 12. 2026 podle Shop Manager Stats obchodu
StorkVisionArt a oficiálního Etsy Open API v3.

## Co Etsy umí a neumí exportovat

- Shop Manager **Stats** ukazuje za zvolené období visits, orders,
  conversion rate a revenue, rozpad **How shoppers found you**,
  vyhledávací fráze pod **Etsy Search** a tabulku listingů s views,
  favorites, orders a revenue.
- Stats nenabízí CSV export návštěvnosti. **Download Data** obsahuje
  listingy, objednávky a platby, ne visits/views/favorites, zdroje
  návštěvnosti ani vyhledávací fráze.
- Proto se návštěvnost zapisuje jako **snapshot** přes GUI CSV nebo
  MCP `manager_analytics_import_traffic` (`records` / `csv_text`).
  Scraping Shop Manageru se nepoužívá.
- Etsy API v3: detail listingu (`getListing`,
  `ShopListingWithAssociations`) má `num_favorers` a `views`.
  `views` se podle oficiálního schématu tabuluje jednou denně jen
  pro aktivní listingy, není realtime a hodnota 0 může znamenat i
  dosud nespočítanou hodnotu, neaktivní listing při tabulaci nebo
  chybu. API nedává visits obchodu, zdroje návštěvnosti,
  vyhledávací fráze ani periodické orders/revenue ze Stats.
  Kumulativní API views/favorites proto nenahrazují Stats snapshot;
  denní API snapshoty a přírůstky jsou samostatný bod 133
  (původně 130), viz `docs/qc-poplatky-snapshoty-health.md`.

## Dimenze snapshotu

Jeden import za stejné období může obsahovat všechny dimenze.
Dashboard je nikdy nesčítá dohromady:

| `dimension` | Význam | Povinná identita |
|---|---|---|
| `shop_total` | celek obchodu | období |
| `traffic_source` | visits podle zdroje | `traffic_source` |
| `listing` | views/favorites/orders/revenue listingu | `etsy_listing_id`, SKU nebo `listing_title` |
| `listing_source` | visits listingu z konkrétního zdroje | listing + `traffic_source` |
| `search_term` | visits z vyhledávací fráze | `search_term` |

Každý řádek nese `period_start`, `period_end`, zdroj dat importu
(`source`, doporučeně `shop_manager_stats_snapshot`) a
`imported_at`. Chybějící metrika zůstává `NULL` / neznámá, nikdy se
nedoplňuje nulou. Opakovaný import stejného snapshotu řádky
aktualizuje, nevytváří duplicity.

Listing, který zatím není v lokální evidenci (například expirovaný),
se zachová přes `etsy_listing_id` a/nebo `listing_title` a
`listing_state`. Nezamění se za celek obchodu. Po pozdějším převzetí
listingu do evidence se při reimportu spojí přes Etsy ID.

## CSV formát pro GUI

Hlavička může použít anglické názvy polí nebo aliasy z importéru.
Minimální užitečná hlavička:

```csv
period_start,period_end,dimension,traffic_source,etsy_listing_id,listing_title,listing_state,search_term,visits,views,favorites,orders_count,revenue_amount,revenue_currency,conversion_rate
2026-11-23,2026-12-22,shop_total,,,,,,7,6,0,0,0,EUR,0%
2026-11-23,2026-12-22,traffic_source,Etsy Search,,,,,0,,,,,,
2026-11-23,2026-12-22,listing,,4644057214,Two Storks at Sunset,active,,,3,0,0,0,EUR,
```

Názvy zdrojů ze Stats se normalizují, například
`Etsy app and pages` → `etsy_app_and_pages`,
`Direct and referral traffic` → `direct_and_referral`,
`Etsy marketing and SEO` → `etsy_marketing_and_seo`.

## Dashboard a týdenní report

- Přesný snapshot dotazovaného období má přednost před kratšími
  snapshoty uvnitř něj. All-time snapshot se proto nesčítá s
  last-30-days snapshotem.
- Visits se berou z celku obchodu, jinak z rozpadu po zdrojích,
  jinak z listingů. Views/favorites z celku, jinak z listingů.
- Rozpady se kontrolují proti celku. Nesoulad se označí jako
  neúplná data, celek se ale nezahodí.
- Orders/revenue ze snapshotu se použijí, když chybí detailní
  import objednávek. Když detailní objednávky existují, mají
  přednost a rozdíl proti snapshotu se vypíše mezi neznámé položky.
- Dashboard i týdenní report ukazují visits, views, favorites,
  orders, conversion rate, views/visit, favorites/views, zdroje
  návštěvnosti, vyhledávací fráze a tabulku listingů.
- Konverze se počítá jen z naměřených visits a orders za stejné
  období. Diagnostika zůstává hypotézou, žádná automatická změna
  ceny ani titulku se z ní nespouští.

## Provozní rytmus

1. Jednou týdně importovat snapshot předchozího týdne: celek,
   zdroje a listingy.
2. Jednou měsíčně přidat vyhledávací fráze.
3. Baseline 22. 12. 2026: last 30 days 23. 11.–22. 12. 2026 a
   all time, které Stats označují jako 2024–2026. Pro all-time
   snapshot se používá kalendářní rozsah 2024-01-01–2026-12-22;
   přesný začátek all time Stats nezveřejňuje. Expirovaný
   Neuschwanstein Castle Art Print má `listing_id` 1806013466 a
   v baseline je zachovaný i bez lokální vazby.
4. Denně lze read-only uložit API snapshot aktivních listingů
   (`manager_listing_api_snapshots_collect`, X dvoufázově, nebo
   potvrzené tlačítko v GUI). Přírůstky se počítají jen mezi
   srovnatelnými aktivními snapshoty; pokles čítače je reset/neznámý,
   ne záporný přírůstek.
5. Po importu porovnat dashboard se Stats a zopakovat import;
   druhý import musí hlásit jen aktualizace, žádné nové řádky.
   Baseline ověření: první import 39 nových řádků, druhý
   0 nových a 39 aktualizovaných; dashboard souhlasil se Stats
   pro last 30 days i all time.
