# Inventura lokálního skladu — doplnění bodů 1 a 5 vyvoj.md

Datum: 17. prosince 2026
Metoda: skriptované přečtení `automation/02_Warehouse/`, `data/sku_registry.json`, `data/manager.db` a `03_Metadata/listing_data.json` každého produktu. Nic se nemazalo ani nepřesouvalo; databáze byla jen čtena. Žádné volání na Etsy.

## 1. Stav skladu (5 produktů)

| SKU | Typ | Složky | Soubory | Master | Print | Marketing | Delivery | Cena |
|---|---|---|---|---|---|---|---|---|
| SP-261123-02-S | single | kompletní (00_Masters, 01_Print_Files_Ready, 02_Marketing_Assets, 03_Metadata) | 18 | 1 | 5 | 8 | 3 | 5,90 EUR |
| SP-261123-02-B | bundle | kompletní | 42 | 5 | 25 | 8 | 2 | 9,90 EUR |
| SP-261123-03-B | bundle | kompletní | 29 | 3 | 15 | 8 | **0** | 7,90 EUR |
| SP-261123-04-B | bundle | kompletní | 36 | 4 | 20 | 8 | 2 | 9,90 EUR |
| SP-261123-05-B | bundle | kompletní | 46 | 6 | 30 | 8 | **0** | 8,90 EUR |

Poznámka k adresářům: standardní názvy jsou `00_Masters` a `01_Print_Files_Ready`; dřívější poznámka o „chybějících" `00_Master_Source`/`01_Print_Files` byla falešný poplach z jiných názvů. Všechny 4 adresáře má každý produkt.

## 2. Neúplné produkty (otevřená otázka z 14. 12. zodpovězena)

Neúplné jsou **SP-261123-03-B** (Japandi Minimalist Botanical) a **SP-261123-05-B** (Vintage Botanical Kitchen Herb):

- chybí jim složka `04_Delivery` (download PDF/odkazy pro kupující); ostatní 3 produkty ji mají,
- oba mají v `03_Metadata` jen `listing_data.json` a `market_research.json` (02-B navíc `BUNDLE_INFO.txt` — ten 05-B nemá),
- všechny 5 produktů mají v `listing_data.json` prázdné `file_paths: {}` — digital files se na draft nikdy nenahrály z metadat.

## 3. listing_id — dřívější anomálie už neplatí

K 14. 12. se uvádělo, že listing_id v metadatech tvoří podezřele sekvenční řadu 4541234567–4541234571. Aktuální stav:

- `listing_data.json` žádného produktu už neobsahuje `listing_id`,
- databáze (`listings`) má reálné ID jen u 2 produktů a nejsou sekvenční: SP-261123-02-B → **4623569757**, SP-261123-04-B → **4623602219** (zdroj `metadata_import`, stav draft, `link_verified_at` prázdné),
- zbývajícím 3 produktům chybí `etsy_listing_id` úplně (SP-261123-02-S, -03-B, -05-B).

Anomalie byla zjevně pozůstatek starších testovacích dat; teď hrozí spíš opak — 3 produkty bez ID. Ověření ID proti živému Etsyu zůstává na majiteli (bez souhlasu se živými akcemi se nedotýkám).

**Aktualizace 17. 12. 2026 (rozhodnutí majitele):** Majitel potvrdil, že na Etsyu nemá žádné drafty, takže obě ID (`4623569757`, `4623602219`) byla zrušena a vazby (`etsy_listing_id`, `link_source`, `link_verified_at`) v tabulce `listings` nastaveny na `NULL` (záloha: `data/backups/manager_backup_2026-12-17_idfix.db`). Lokální produkty mají tedy **0 vazeb na Etsy** (tři externí aktivní listiny `EXT-*` zůstaly beze změny).

## 4. sku_registry vs. sklad — nesrovnalosti

Registr přidělil **9 SKU** (den 261122: 2× S; den 261123: 2× S + 5× B), ve skladu jsou jen **5 složky** (1× S + 4× B):

- chybí 3 single produkty: SP-261122-01-S, SP-261122-02-S, SP-261123-01-S (přidělená čísla bez složky),
- chybí 1 bundle: přiděleno 5× B pro den 261123, složky jsou jen -02-B až -05-B (pravděpodobně neexistuje -01-B).

Není to nutně chyba — mohlo jít o rezervace čísel. Zapsáno pro úplnost; nic se nedomýšlí ani nemaže.

## 5. Baseline katalogu (aktualizace bodu 5)

| Ukazatel | Hodnota k 17. 12. 2026 | Zdroj |
|---|---|---|
| Lokální produkty celkem | 5 (1 single, 4 bundly) | sklad + `products` v manager.db |
| Souborů ve skladu | 171 | `product_files` |
| Ceny | 5,90–9,90 EUR | `listings.price` (dřívější průměr 10,14 zahrnoval starší hodnoty; aktuálně 5,90/7,90/8,90/9,90/9,90, průměr 8,50) |
| Evidované drafty | 5 (stav `draft`, 0 aktivních) | `listings.state` |
| Drafty s reálným listing_id | 2 z 5 (4623569757, 4623602219), neověřené proti Etsyu | `listings.etsy_listing_id` |
| Publikované listiny | 0 | `listings.state` |
| Sync z 15. 12. (živé Etsy, majitel) | 3 aktivní listiny `remote_only`, 0 spárovaných se skladem | `data/sync_report.json` |

Pozor k rozporu: sklad eviduje 0 aktivních, ale sync report z 15. 12. našel na Etsy 3 aktivní listiny (1808154876, 1818651713, 1819849563), které se nepodařilo spárovat s lokálními produkty. To je reálná nesrovnalost mezi obchodem a skladem, kterou musí majitel vysvětlit (starší ruční publikace?).

**Vyřízeno 17. 12. 2026 (rozhodnutí majitele: spárovat):** 3 aktivní listiny byly zapsány do databáze řídicí vrstvy jako externí produkty (`sku = EXT-<listing_id>`, `production_status = external`, bez složky ve skladu) s vazbou listingů (`state = active`, `link_source = etsy_sync`, ověřeno). Záloha databáze před změnou: `data/backups/manager_backup_2026-12-17_pary.db`. Příští synchronizace z GUI je už najde jako spárované a nesrovnalost `remote_only` zmizí. Ceny nebyly v sync reportu uvedeny — doplní se při příští synchronizaci. Majitel má tyto produkty ve skladu doplnit, pokud je chce dál spravovat z aplikace.

## 6. Co zůstává na majiteli (uzavření bodů 1/5)

1. Ověřit 2 listing_id (4623569757, 4623602219) na živém Etsyu a doplnit ID 3 zbývajícím produktům (nové drafty přes schválený tok).
2. Doplňit `04_Delivery` u SP-261123-03-B a SP-261123-05-B (download PDF/odkazy) a `file_paths` v metadatech.
3. Vysvětlit 3 aktivní listiny na Etsyu, které nejsou ve skladu (sync 15. 12.), a rozhodnout: spárovat, nebo archivovat.
4. Vysvětlit 4 přidělená SKU bez složek (3× S, 1× B) — rezervace, nebo ztracené produkty.
