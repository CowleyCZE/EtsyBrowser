# Analýza — body 1, 2, 5 a 6 z vyvoj.md

Datum: 12. prosince 2026
Rozsah: inventář dat viditelných v repozitáři CowleyCZE/EtsyBrowser (větev main) a požadavky řídicí vrstvy podle dokumentu systému v2.0. Lokální produktový sklad na počítači majitele není součástí repozitáře, proto jsou body 1, 5 a 6 uzavřeny jen částečně (stav `[~]` ve vyvoj.md) a jejich dokončení vyžaduje data z lokálního skladu.

## Bod 1 — Inventář stávajících dat (částečně)

V repozitáři je 115 souborů. Rozložení hlavních částí: gui/ 31, automation/ 20, tests/ 14, src/ 11, data/ 8, oauth/ 5, docs/ 1.

Datové soubory v repozitáři:

| Soubor | Stav |
| --- | --- |
| data/sku_registry.json | Záznamy pro 2 dny: 261122 (S: 2), 261123 (S: 2, B: 5). Naznačuje přidělená SKU, sám o sobě nedokazuje existenci produktových složek. |
| data/jobs_history.json | 12 úloh v historii (11 done, 1 failed). |
| data/prompts.json | 5 bundle promptů. |
| data/mockup_templates.json | 3 kategorie šablon (Obyčejný byt, Střední třída, Luxusní sídlo), celkem 13 šablon; 13 PNG podkladů je v automation/1_Mockup_Sablony/. |
| data/archive/ | Archiv starších promptů a README (3 soubory). |
| products.csv | Pouze hlavička, žádné produkty. |
| Produktové složky Singles/Bundles | V repozitáři nejsou (sklad je lokální, mimo git). Počet produktů a listing_data.json proto z repozitáře nelze ověřit. |
| Uložené výzkumy market_research | V repozitáři nejsou; vznikají lokálně. |

Nesrovnalosti a závěry:

- SKU registr ukazuje přidělená pořadová čísla, ale bez lokálního skladu nelze ověřit, kolik produktových složek skutečně existuje a zda mají kompletní strukturu (00_Master_Source / 01_Print_Files / 02_Marketing_Assets / 03_Metadata).
- products.csv je prázdný, takže CSV není zdrojem pravdy o katalogu; zdrojem budou produktové složky a po etapě 1 databáze.
- Dokončení bodu 1: na počítači majitele spočítat složky Singles/Bundles, ověřit listing_data.json u každé a porovnat se sku_registry.json. Nic se při tom nemaže.

## Bod 2 — Požadavky řídicí vrstvy jako ověřitelné podmínky (hotovo)

Podmínky navázané na dokument systému v2.0 (kapitoly v závorkách):

1. Niku lze založit a propojit s klíčovými slovy; každé slovo má zdroj, datum, zemi a jazyk. (kap. 5, 14)
2. Pro jednu niku lze evidovat nejméně 10 konkurenčních listingů včetně historických snapshotů ceny. (kap. 5, 14)
3. Příležitost lze ohodnotit všemi šesti kritérii skóre 100 bodů a zobrazit podklady každé složky; chybějící vstup je označen jako neznámé. (kap. 7)
4. Bez schválení majitele nelze příležitost převést do výroby ani publikovat; schválení se zapisuje do Approvals a Change_Log. (kap. 6)
5. Stávající produkty se importují podle SKU idempotentně, bez duplicit a bez mazání/přesouvání souborů. (kap. 5.3)
6. Produkt může mít více souborů, verzí a licenčních záznamů; bez licenční evidence nelze publikovat. (kap. 8, 14)
7. Draft přes Etsy API nevznikne duplicitně; před vytvořením se ověří existující etsy_listing_id. (kap. 3.3)
8. Čistý výnos se počítá z konfigurovatelných sazeb Fee_Rates a uvádí předpoklady i neznámé položky. (kap. 9)
9. Objednávky a návštěvnost lze importovat idempotentně a přiřadit k listingům; dashboard ukazuje zdroj, období a datum aktualizace každé metriky. (kap. 10)
10. AI doporučení odlišují naměřený údaj, pozorování, výpočet, odhad, hypotézu a neznámé a uvádějí míru jistoty. (kap. 7.1)
11. Žádné tajemství není v gitu ani v databázi; záloha databáze a souborů existuje a obnova je vyzkoušená. (kap. 12, 14)
12. Rozhodnutí majitele z 12. 12. 2026: databáze SQLite, hybridní úložiště se zálohami do cloudu včetně Google Drive, Selenium jako omezený fallback s útlumem. (vyvoj.md body 7, 9, 13)

KPI řídicí vrstvy: visits, views, favorites, orders, conversion rate, revenue, net contribution; každá metrika se zdrojem, obdobím a datem aktualizace. (kap. 10.1)

## Bod 5 — Baseline katalogu a obchodu (částečně)

| Ukazatel | Hodnota k 12. 12. 2026 | Zdroj |
| --- | --- | --- |
| Etsy drafty | 0 (majitel odstranil všechny drafty) | sdělení majitele 12. 12. 2026 |
| Publikované listingy | nezjištěno | vyžaduje Shop Manager / API |
| Produkty v lokálním skladu | nezjištěno (mimo repozitář) | vyžaduje lokální inventář bodu 1 |
| Přidělená SKU podle registru | 261122: S do 2; 261123: S do 2, B do 5 | data/sku_registry.json |
| Úlohy v historii | 12 (11 done, 1 failed) | data/jobs_history.json |
| Bundle prompty / mockup šablony | 5 / 13 | data/prompts.json, data/mockup_templates.json |

Dokončení bodu 5: doplnit počet publikovaných listingů a lokálních produktů po inventáři na počítači majitele.

## Bod 6 — Audit licencí (částečně)

- V repozitáři není žádná evidence licencí (Licenses_Assets zatím neexistuje) ani doklady k fontům, assetům či mockup šablonám.
- Původ 13 PNG mockup šablon v automation/1_Mockup_Sablony/ není v repozitáři zdokumentován.
- Dokud audit na lokálním skladu neproběhne, považují se všechny stávající produkty za licenčně neověřené a žádný z nich se nemá publikovat bez doplnění licence (viz bod 57 ve vyvoj.md).
- Dokončení bodu 6: u každého lokálního produktu zapsat zdroj obrázku (AI generování / vlastní / externí asset), použité fonty a licenci; produkty bez dokladu označit.

## Otevřené body z Etapy 0

- Bod 14 (zneplatnit uniklý Pollinations klíč) a bod 15 (rotace přihlašovacích údajů) zůstávají otevřené rozhodnutím majitele z 12. 12. 2026 pokračovat bez nich. Riziko trvá: uniklý klíč může být zneužit, dokud není zneplatněn. Body 14–15 blokují živé generování a publikaci, neblokují analýzu, návrh ani lokální vývoj databáze.
- Bod 16 je hotový: majitel 12. 12. 2026 odstranil všechny drafty včetně nekompletního draftu z 6. 12. 2026.
- Bod 17 (ověření uploadu velkého ZIP) a bod 18 (ověření aktivace přes API) zůstávají otevřené; po smazání draftů je bude nutné ověřit na novém schváleném draftu.
