# QC, poplatky, API snapshoty a listing health (body 131–134)

Stav: lokálně implementováno 24. 12. 2026; čeká na schválení pushe,
nasazení na notebook a živé ověření. Tato dávka sama nic nepushla,
nenasadila, nezměnila na Etsy, negenerovala obrázky a nenasadila
poplatky do živé databáze.

## 131. QC brána kompozice/upscaleru

Po upscale artworku běží automatická kontrola proti zdroji:

- očekávané rozměry výstupu,
- téměř černý, téměř bílý nebo prázdný obraz,
- extrémní ztráta barevné variance,
- podezřelé dlaždicování/opakování,
- hrubá barevná odchylka po zmenšení zdroje i výstupu na společnou
  velikost.

Prahy jsou konzervativní a zdrojově relativní, aby legitimní
minimalistický poster s velkou plochou pozadí nebyl zamítnut jen za
nízkou varianci. QC metriky, prahy, selhání a varování se ukládají do
`quality_control` v composition JSON/provenance a vrací se v MCP
odpovědi kompozice; GUI kandidátů ukazuje výsledek QC a důvod
fallbacku.

Režimy upscaleru:

- `auto`: QC selhání, timeout nebo chyba ověřeného Real-ESRGANu vede
  na Lanczos. Evidence poctivě říká, že jde o Lanczos fallback,
  nikoli AI upscale, a obsahuje důvod i QC neúspěšného pokusu.
- `realesrgan`: QC selhání, timeout nebo chyba kompozici jasně
  odmítne; fallback se tiše nepoužije a výsledek se neoznačí jako
  úspěch.
- `lanczos`: Lanczos výstup prochází stejnou QC bránou.

## 132. Seed potvrzených CZ/EUR poplatků

Sazby potvrdil majitel 12. 12. 2026 pro český platební účet bez DIČ
a listování v EUR:

| Poplatek | Sazba |
|---|---|
| listing | 0,20 USD |
| transaction | 6,5 % |
| payment_processing | 4 % + 0,30 EUR |
| regulatory | 0 % |
| vat_on_fees | 21 % |

`manager_fee_rates_seed_cz` (W) má výchozí `dry_run=true` a
`idempotency_key`. Náhled nic nezapisuje. Živý běh chybějící sazby
vloží, shodné ponechá a skutečná vložení auditovává. Pokud existuje
odlišná překrývající se ručně upravená sazba, seed nic nepřepíše ani
částečně nevloží a vrátí konflikt. Stejný náhled a potvrzené tlačítko
je v GUI `/manager/health`.

Listing poplatek zůstává v USD; kalkulátor ho přepočte jen kurzem
dodaným volajícím. Po seedu fungují `manager_price_calculate` i
`manager_price_recommendation`, pokud je pro USD poplatek dodaný kurz.

## 133. Denní API snapshoty views/favorites

Migrace v14 přidává `listing_api_snapshots`:

- interní `listing_id` (je-li listing evidovaný),
- `etsy_listing_id`,
- `snapshot_date` a `captured_at` v UTC,
- kumulativní `views` a `num_favorers` (chybějící hodnota je `NULL`,
  tedy neznámá, nikdy nula),
- `state=active`, `source`, volitelný `title`,
- unikátnost `(etsy_listing_id, snapshot_date)`.

Opakovaný sběr téhož UTC dne řádek idempotentně aktualizuje; starší
zachycení novější nepřepíše a neznámá hodnota nemaže známou.

MCP nástroje:

- `manager_listing_api_snapshots_collect` (X, dvoufázově): dry-run bez
  sítě, živý běh jen čte aktivní listingy z Etsy API se stránkováním
  a zapisuje lokální snapshot; na Etsy nic nemění.
- `manager_listing_api_snapshots_list` (R): uložené snapshoty.
- `manager_listing_api_snapshots_increments` (R): přírůstky jen mezi
  srovnatelnými aktivními snapshoty. Záporný rozdíl čítače je
  `reset`/neznámý s přírůstkem `null`, nikdy záporný přírůstek.

GUI `/manager/analytics` ukazuje poslední snapshoty a přírůstky a má
potvrzené tlačítko read-only sběru. Dashboard je vrací v samostatné
sekci `api_snapshots`. Nejde o Etsy Stats visits, zdroje ani
vyhledávací fráze a hodnoty se se Stats nesčítají.

## 134. Listing health / next-best-action

`manager_listing_health` (R) a GUI `/manager/health` read-only
vyhodnocují evidované produkty/listingy:

- licenční evidenci,
- delivery URL z `listing_data.json`,
- obrázky a finální soubory,
- vazbu na Etsy a ověření syncu,
- draft versus active,
- cenu a existenci sazeb poplatků,
- Stats návštěvnost a denní API snapshoty,
- lokální stav cloud zálohy.

Výstup obsahuje stav produktu/listingů, kontroly, explicitní neznámé
a prioritizované další kroky s důvodem a odkazem na nástroj/GUI.
Health nic automaticky nepublikuje, nemaže ani nemění cenu.

## Počty nástrojů a ranní ověření

Před dávkou: 199 nástrojů (R91/W82/X19/D7), write klíč viděl 192.
Po dávce: 204 nástrojů (R94/W83/X20/D7), write klíč má vidět 197.

Po schválení pushe a vzdálené aktualizaci notebooku:

1. Ověřit health, commit, DB schéma v14 a 197 nástrojů write scope.
2. Spustit dry-run a potom seed poplatků; ověřit kalkulaci a
   doporučenou cenu s dodaným USD kurzem.
3. Spustit dry-run a první read-only sběr API snapshotů; ověřit
   seznam a to, že přírůstky zatím bez druhého dne nevymýšlejí data.
4. Ověřit QC na další kompozici; explicitní Real-ESRGAN nesmí při
   QC selhání/timeoutu hlásit úspěch a auto režim musí evidovat
   Lanczos fallback.
5. Otevřít `/manager/health` a zkontrolovat prioritizované akce.
