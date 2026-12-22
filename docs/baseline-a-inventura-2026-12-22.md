# Baseline a inventura katalogu a obchodu (body 1 a 5)

Stav k 22. 12. 2026 odpoledne, zjištěný živě jen přes MCP nástroje
(health, warehouse_health, products_list, research_list,
manager_overview, manager_listing_links_list, sync, analytika).
Nic nebylo mazáno ani měněno; inventura je read-only.

## Sklad (lokální produkty)

- Celkem **5 produktů**: 1 single (Melnik SP-261123-02-S) a
  4 bundle (Botanical Line Art SP-261123-02-B, Japandi
  SP-261123-03-B, Hydrangea SP-261123-04-B, Vintage Herb
  SP-261123-05-B).
- `warehouse_health`: 1 zdravý, 4 s problémy, celkem 4 nálezy;
  stavy: 3× nový, 2× draft na Etsy (podle lokální evidence).
- Výzkumy: **3** uložené (Vintage Botanical Kitchen Herb,
  Grandmillennial Blue & Blush Hydrangea, Japandi minimalist
  botanicals).
- Databáze řídicí vrstvy: schéma v8, integrita OK, záloha
  `manager-20261222-141256.db` ověřená (8 produktů vč. externích,
  8 listingů, 3 výzkumy v DB).

## Etsy obchod StorkVisionArt

- Sync 22. 12. 2026 14:22: na Etsy **5 listingů, 4 spárované**
  s lokální evidencí.
- **Draft Melnik** `listing_id 4646215119` vytvořený 22. 12. přes
  API po schválení majitele v GUI: 5,90 EUR, množství 999,
  8 obrázků + digitální soubory, **nepublikováno**, vazba
  ověřená (`api_upload`).
- **Aktivní Two Storks at Sunset** `listing_id 4644057214` je na
  Etsy bez lokální vazby (remote-only podle syncu) — kandidát na
  převzetí do skladu (nový bod 120).
- Dřívější aktivní listingy bez lokální vazby (Dramatic Seascape,
  Prague Castle, Dunrobin Castle) jsou v DB jako externí
  neověřené vazby z importu metadat.

## Nesrovnalosti

- **Neověřené vazby** Botanical Line Art (`4623569757`) a
  Hydrangea (`4623602219`): ID na Etsy neexistují, sync je hlásí
  jako nenalezené. Odstranění chybné vazby je destruktivní (D)
  a vyžaduje schválení majitele (nový bod 121).
- Warehouse health hlásí problémy u 4 z 5 produktů (mj. právě
  neověřené vazby a chybějící delivery URL bundlů).
- Licence: **0 z 5 produktů ověřeno** (audit 14. 12. 2026);
  draft Melnik se bez doložené licence nepublikuje (bod 6).
- GUI na notebooku běží na portu 8081 (8080 drží SearXNG);
  health detekce portu opravena v této dávce (identita odpovědi
  + runtime soubor se skutečným portem).

## Analytika (baseline)

- Objednávky za období: **0**; návštěvnost, zobrazení a oblíbené:
  **neznámé** (žádná importovaná data návštěvnosti).
- Týdenní report 15.–22. 12. 2026 vrácený přes MCP; KPI bez
  dat se hlásí jako neznámé, ne jako nuly.

Tento report je baseline pro pozdější měření (bod 5) a inventura
dat bez mazání (bod 1). Další inventuru zopakovat po převzetí
Two Storks a odstranění neověřených vazeb.
