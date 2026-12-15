# Vývoj — StorkPilot AI Etsy Manager (EtsyBrowser + řídicí vrstva)

Vytvořeno: 11. prosince 2026

Zdroj: dokument systému „AI Etsy Manager + EtsyBrowser“ v2.0 (11. 12. 2026), specifikace AI Etsy Manager v1.0 a repozitář CowleyCZE/EtsyBrowser (větev main). EtsyBrowser se nepřepisuje — stává se výkonným jádrem; body níže přidávají řídicí vrstvu a uzavírají otevřené problémy z opravy-todo.md.

## Pravidla tohoto souboru

- Stavy: `[ ]` hotovo-ne, `[~]` rozpracováno, `[x]` hotovo. Zaškrtnutí není důkaz — hotový bod musí mít datovanou poznámku s důkazy.
- `[MANUÁLNĚ]` = vyžaduje externí data, živé prostředí nebo zásah uživatele; AI bod sama neplní ani neoznačuje jako hotový.
- `[ČEKÁ NA ROZHODNUTÍ UŽIVATELE]` = bod není připraven k práci, dokud uživatel neodpoví; rozhodnutí se zapíše do poznámky bodu.
- Pořadí: podle fází, priorit (P1 → P2 → P3) a závislostí; závislý bod se neplní před bodem, na kterém závisí.
- Nová zjištění mimo rozsah bodu se zapisují jako nové body na konec příslušné sekce s dalším volným číslem, nikoli jako úprava cizího bodu.
- Ověření každého bodu je konkrétní: testy projektu (`python -m pytest tests`), lint (`ruff check . --select E9,F63,F7,F82`) nebo popsaný manuální postup s reportem v docs/. Testy nikdy nevolají živá API.
- Žádná publikace, draft, změna ceny ani mazání na živém Etsy bez výslovného potvrzení uživatele. Žádná tajemství do gitu ani databáze.

### Výjimky ze závislostí (zapsáno 12. 12. 2026, vylepšení 9)

Následující hotové body formálně předběhly závislost, která je
rozpracovaná [~] nebo manuální [ ]; hotová je vždy jen část, která
závislost nepotřebuje (offline kód/testy/dokumentace), zbytek dál
čeká na majitele/data a bod závislosti se tím neuzavírá:

- Body 2 a 9 před bodem 1 (inventář lokálního skladu): požadavky
  a rozhodnutí o úložišti šly z repozitáře a specifikace.
- Bod 13 před bodem 3 (oprávnění Etsy API): rozhodnutí o Selenium
  fallbacku oprávnění nepotřebuje.
- Bod 21 před bodem 15 (rotace přístupů): audit tajemství je
  předpoklad rotace, ne naopak; bod 14/15 dál blokují živé akce.
- Bod 22 před bodem 19: schéma/migrace vznikly před zálohovací
  rutinou skladu; záloha před migrací je součástí bodu 22/28.
- Body 42 a 43 před bodem 3: importéry objednávek/návštěvnosti
  jsou offline na exportech; živé API oprávnění dál chybí.
- Bod 57 před bodem 6 (licenční audit skladu): brána licenci
  vynucuje, audit konkrétních produktů dál chybí.
- Bod 58 před body 3 a 18: offline část API cest hotová, živé
  ověření aktivace dál čeká na majitele.
- Bod 73 před bodem 19: cloud export databáze hotový offline,
  záloha skladu dál čeká na lokální data majitele.

## A. Analýza a požadavky

- [~] 1. Inventarizovat stávající data: produktové složky Singles/Bundles, listing_data.json, sku_registry.json, uložené výzkumy, jobs_history.json a products.csv; sepsat počty a nesrovnalosti do docs/ | Priorita: P1 | Závislosti: žádné | Ověření: Report v docs/ s počty; kontrola proti sku_registry.json bez mazání dat
  - Poznámka po dokončení: Částečně (12. 12. 2026): inventář repozitáře v docs/analyza-body-1-6_2026-12-12.md (115 souborů, data/ 8 souborů, products.csv prázdný). Zbývá inventář lokálního skladu Singles/Bundles na počítači majitele.
  - Aktualizace 14. 12. 2026: import z GUI majitele = inventář lokálního skladu (5 produktů, 171 souborů, 3 výzkumy, 0 nesrovnalostí importu); soupis a nesrovnalosti v docs/licencni-audit-2026-12-14.md. Bod zůstává [~]: listing_id v metadatech všech 5 produktů tvoří podezřele sekvenční řadu 4541234567–4541234571 a nejsou ověřená proti Etsy (sync 12. 12. u 3 produktů draft na Etsy nenašel), importní report neuvádí, které 2 produkty jsou neúplné, a chybí download odkazy bundlů. Uzavření vyžaduje ověření/opravu ID majitelem a doplnění těchto údajů.

- [x] 2. Potvrdit požadavky řídicí vrstvy podle dokumentu systému v2.0: moduly, KPI, schvalovací brány a akceptační kritéria převést na ověřitelné podmínky | Priorita: P1 | Závislosti: 1 | Ověření: Seznam podmínek v docs/ navázaný na kapitoly dokumentu v2.0
  - Poznámka po dokončení: Doplněno (12. 12. 2026): 12 ověřitelných podmínek a KPI v docs/analyza-body-1-6_2026-12-12.md, včetně rozhodnutí bodů 7, 9 a 13.

- [ ] 3. [MANUÁLNĚ] Ověřit rozsah oprávnění Etsy API aplikace (objednávky, statistiky, aktivace draftu) v Etsy Developer Console a Shop Manageru | Priorita: P1 | Závislosti: žádné | Ověření: Zápis výsledku do docs/cli_report_<datum>.md; bez živých změn na Etsy
  - Poznámka po dokončení:

- [ ] 4. [MANUÁLNĚ] Ověřit aktuální limity free tarifů používaných AI služeb (Groq, Pollinations) a zapsat je včetně data | Priorita: P2 | Závislosti: žádné | Ověření: Zápis do docs/ s datem ověření a zdrojem
  - Poznámka po dokončení:

- [~] 5. Zaznamenat výchozí stav katalogu a obchodu (počty produktů/draftů/publikovaných listingů) jako baseline pro pozdější měření | Priorita: P2 | Závislosti: 1 | Ověření: Baseline report v docs/; shoda s inventářem bodu 1
  - Poznámka po dokončení: Částečně (12. 12. 2026): baseline v docs/analyza-body-1-6_2026-12-12.md — drafty 0 po odstranění majitelem, SKU registr a historie úloh z repozitáře. Zbývá počet publikovaných listingů a lokálních produktů.
  - Aktualizace 14. 12. 2026: baseline z importu majitele v docs/licencni-audit-2026-12-14.md — 5 lokálních produktů (1 single, 4 bundly), 171 souborů, 3 výzkumy, ceny 5,90–14,90 EUR (průměr 10,14), 2 neúplné, 0 publikovaných z 5 evidovaných draftů. Bod zůstává [~]: existence draftů na Etsy není ověřená (neověřené sekvenční listing_id, viz bod 1 a 86), takže počet skutečných draftů baseline zatím nepotvrzuje.

- [~] 6. Audit licencí stávajících produktů: fonty, assety a AI původ; označit produkty bez dokladu o licenci | Priorita: P2 | Závislosti: 1 | Ověření: Seznam produktů bez licence v docs/; žádný takový produkt se nepublikuje
  - Poznámka po dokončení: Částečně (12. 12. 2026): v repozitáři není evidence licencí ani původ mockup šablon; všechny stávající produkty jsou do auditu lokálního skladu licenčně neověřené. Detail v docs/analyza-body-1-6_2026-12-12.md.
  - Aktualizace 14. 12. 2026: audit v docs/licencni-audit-2026-12-14.md — licenčně ověřeno 0 z 5 produktů a 0 z 13 mockup šablon; u každého produktu i šablon je sepsáno, co přesně musí majitel doložit (původ obrázků a podmínky AI generování, fonty, šablony, práva třetích osob) a evidence se zapíše do licenses_assets. Bod zůstává [~], dokud majitel licence nedoloží; neověřené produkty se nepublikují.

## B. Návrh

- [x] 7. Zvolit databázi řídicí vrstvy (SQLite / NocoDB / Postgres) a rozhodnutí zapsat | Priorita: P1 | Závislosti: 2 | Ověření: Rozhodnutí zdokumentováno v poznámce bodu
  - Poznámka po dokončení: Doplněno (12. 12. 2026): Uživatel zvolil možnost A — lokální SQLite (zdarma, bez hostingu, běží vedle stávajícího GUI, záloha jako jeden soubor).

- [x] 8. Navrhnout schéma databáze: 20 tabulek ze specifikace + Research_Runs, Jobs, Approvals, Fee_Rates a vazby na SKU, složku produktu a etsy_listing_id | Priorita: P1 | Závislosti: 7 | Ověření: Schéma v docs/; revize proti kapitole 5 dokumentu v2.0
  - Poznámka po dokončení: Doplněno (12. 12. 2026): schéma 24 tabulek (20 ze specifikace + research_runs, jobs, approvals, fee_rates) v docs/navrh-ridici-vrstvy.md kap. 1, včetně vazeb SKU/složka/etsy_listing_id. Baseline před dávkou: 199 testů prošlo, ruff bez chyb.

- [x] 9. Zvolit úložiště produktových souborů a záloh (lokálně / OneDrive / hybrid) a rozhodnutí zapsat | Priorita: P1 | Závislosti: 1 | Ověření: Rozhodnutí zdokumentováno v poznámce bodu
  - Poznámka po dokončení: Doplněno (12. 12. 2026): Uživatel zvolil možnost A — hybrid (soubory lokálně jako dnes, zálohy do cloudu) a doplnil Google Drive jako cloudové úložiště záloh vedle případného OneDrive.

- [x] 10. Navrhnout rozhraní mezi řídicí a výkonnou vrstvou: zadání výroby, návrat výsledku úlohy, idempotence importů a draftů | Priorita: P1 | Závislosti: 8 | Ověření: Návrh v docs/ včetně pravidel prevence duplicit
  - Poznámka po dokončení: Doplněno (12. 12. 2026): rozhraní vrstev a 6 pravidel idempotence/prevence duplicit v docs/navrh-ridici-vrstvy.md kap. 2.

- [x] 11. Navrhnout schvalovací brány (výroba, publikace, cena, mazání) a režimy AI (doporučovat/připravovat vs. povolené akce) | Priorita: P1 | Závislosti: 2 | Ověření: Návrh v docs/; žádná obchodní akce bez brány
  - Poznámka po dokončení: Doplněno (12. 12. 2026): 4 brány (výroba, publikace, cena, mazání) a režimy AI v docs/navrh-ridici-vrstvy.md kap. 3; kódová cesta k obchodní akci musí ověřit schválení.

- [x] 12. Navrhnout bezpečnostní model: tajemství mimo git i databázi, nejmenší oprávnění, auditní Change_Log, zálohy a obnova | Priorita: P1 | Závislosti: 2 | Ověření: Návrh v docs/; kontrola, že schéma neobsahuje pole pro klíče/tokeny
  - Poznámka po dokončení: Doplněno (12. 12. 2026): bezpečnostní model v docs/navrh-ridici-vrstvy.md kap. 4; revizí schématu ověřeno, že neobsahuje pole pro klíče/tokeny/hesla (hlídá i test v bodu 22).

- [x] 13. Rozhodnout o budoucnosti Selenium uploaderu (úplné vyřazení / omezený fallback / ponechání) a rozhodnutí zapsat | Priorita: P2 | Závislosti: 3 | Ověření: Rozhodnutí zdokumentováno v poznámce bodu
  - Poznámka po dokončení: Doplněno (12. 12. 2026): Uživatel zvolil možnost A — omezený fallback s plánem útlumu v etapě 7; oficiální Etsy API je hlavní cesta, Selenium jen pro zdokumentované výjimky.

## C. Implementace — Etapa 0: bezpečnost a stabilizace

- [x] 14. [MANUÁLNĚ] Zneplatnit uniklý Pollinations klíč v jeho UI (bod P0 z opravy-todo.md) | Priorita: P1 | Závislosti: žádné | Ověření: Uživatel potvrdí zneplatnění; starý klíč nefunguje
  - Poznámka po dokončení: Hotovo 12. 12. 2026 – majitel uniklý Pollinations klíč zneplatnil a zadal nový lokálně (mimo git). Bod 15 (rotace ostatních údajů) zůstává otevřený.

- [ ] 15. [MANUÁLNĚ] Rotovat přihlašovací údaje (Etsy heslo, Groq/Pollinations klíče, oauth/.env) a ověřit funkčnost napojení | Priorita: P1 | Závislosti: 14 | Ověření: Diagnostika GUI bez chyb klíčů/tokenu; zápis do docs/cli_report_<datum>.md
  - Poznámka po dokončení:

- [x] 16. [MANUÁLNĚ] Rozhodnout o nekompletním draftu 4633694877: dokončit nahráním chybějícího ZIP, nebo smazat; nepublikovat nekompletní | Priorita: P1 | Závislosti: žádné | Ověření: Stav draftu potvrzen v Etsy UI a zapsán do docs/
  - Poznámka po dokončení: Doplněno (12. 12. 2026): majitel odstranil všechny drafty včetně nekompletního draftu 4633694877; žádný nekompletní draft se nebude publikovat.

- [ ] 17. [MANUÁLNĚ] Řízeně ověřit upload velkého digitálního ZIP po opravě timeoutu na draftu (jen se souhlasem uživatele) | Priorita: P1 | Závislosti: 15, 16 | Ověření: Report v docs/; všechny soubory draftu nahrané, nebo popsaná chyba
  - Poznámka po dokončení:

- [ ] 18. [MANUÁLNĚ] Ověřit aktivaci/publikaci draftu přes Etsy API na jednom schváleném produktu (jen se souhlasem uživatele) | Priorita: P1 | Závislosti: 17 | Ověření: Listing je aktivní, nebo je zdokumentováno, že oprávnění aktivaci nedovoluje a zůstává ruční krok
  - Poznámka po dokončení:

- [ ] 19. Nastavit zálohování produktových složek a konfigurace do cloudu (Google Drive, případně OneDrive dle bodu 9) a vyzkoušet obnovu na kopii | Priorita: P1 | Závislosti: 9 | Ověření: Obnova z zálohy ověřena na testovací kopii; postup v docs/
  - Poznámka po dokončení:

- [ ] 20. [MANUÁLNĚ] Ručně proklikat nové části GUI (hromadné akce, watchdog, synchronizace, diagnostika, náhledy ořezů, editor šablon) | Priorita: P2 | Závislosti: žádné | Ověření: Zápis výsledku a nalezených chyb do opravy-todo.md jako nové body
  - Poznámka po dokončení:

- [x] 21. Audit repozitáře na tajemství a citlivé soubory (config.json, .env, tokeny); nálezy odstranit z gitu a doplnit .gitignore | Priorita: P1 | Závislosti: 15 | Ověření: Kontrola diffu a historie; žádný klíč/heslo v repozitáři
  - Poznámka po dokončení: Doplněno (12. 12. 2026): audit 116 sledovaných souborů a historie — žádný vzor klíče/tokenu/hesla nenalezen; .env ani tokeny v gitu nejsou, vzory .env.example obsahují jen zástupné hodnoty. config.json byl v gitu s prázdnými přihlašovacími poli; přidán do .gitignore a odstraněn z repozitáře (lokální soubor zůstává). Uniklý Pollinations klíč z historie řeší bod 14 (odložen majitelem).

## D. Implementace — Etapa 1: databáze a import

- [x] 22. Implementovat schéma databáze a verzované migrace včetně zálohy před migrací | Priorita: P1 | Závislosti: 8, 19 | Ověření: python -m pytest tests (nové testy migrací) + ruff check . --select E9,F63,F7,F82
  - Poznámka po dokončení: Doplněno (12. 12. 2026): balíček manager/ (db.py) — schéma v1 s 24 tabulkami, verzované migrace, záloha před migrací existující databáze, idempotence. Nové offline testy tests/test_manager_db.py (6). Celkem 205 testů prošlo (baseline 199), ruff bez chyb. Databáze a zálohy jsou v .gitignore.

- [x] 23. Idempotentní import produktových složek a listing_data.json do Products/Listings podle SKU, bez mazání a přesouvání souborů | Priorita: P1 | Závislosti: 22 | Ověření: Testy importu (tmp_path) + opakovaný import nevytvoří duplicity; report nesrovnalostí
  - Poznámka po dokončení: Doplněno (12. 12. 2026): manager/importer.py import_products: idempotentní import Singles/Bundles a listing_data.json podle SKU do products/listings, report nesrovnalostí (chybějící/poškozená metadata, neshoda SKU, duplicitní složky i etsy_listing_id), bez mazání souborů. Testy tests/test_manager_importer.py (3 nové), celá sada 208 passed, ruff čistý.

- [x] 24. Import souborů produktů do Product_Files (cesta, typ, velikost, verze, finální ano/ne) skenem složek | Priorita: P1 | Závislosti: 23 | Ověření: Testy skenu na vzorových složkách; počty sedí s inventářem bodu 1
  - Poznámka po dokončení: Doplněno (12. 12. 2026): import_product_files skenuje složky produktů do product_files (klasifikace master/print/marketing/metadata/delivery, is_final pro print a delivery, verze z názvu, velikost), idempotentní podle (product_id, path), chybějící soubory hlásí bez mazání. Test skenu na vzorové složce prošel, ruff čistý.

- [x] 25. Import uložených výzkumů do Research_Runs včetně zdroje, data a parametrů běhu | Priorita: P2 | Závislosti: 22 | Ověření: Testy importu výzkumů; každý běh má zdroj a datum
  - Poznámka po dokončení: Doplněno (12. 12. 2026): import_research_runs importuje JSON výzkumy do research_runs (query=bundle_theme, zdroj data_source jinak file_import, datum z researched_at/názvu souboru/mtime, parametry včetně ceny a klíčových slov), idempotentní podle (result_file_path, run_at), poškozené soubory hlásí. Test importu prošel, ruff čistý.

- [x] 26. Základní přehledy řídicí vrstvy v GUI: produkty, stavy, filtry podle kategorie/stavu/období | Priorita: P2 | Závislosti: 23 | Ověření: Testy GUI (TestClient) + python -m pytest tests
  - Poznámka po dokončení: Doplněno (12. 12. 2026): stránka /manager v GUI (manager/queries.py overview + šablona manager.html + položka v navigaci): počty produktů/listingů/výzkumů/čekajících schválení, tabulka produktů, filtry kategorie/stav/období, stav bez databáze. Testy TestClient tests/test_manager_gui.py prošly, ruff čistý.

- [x] 27. Zavést Approvals a Change_Log: každé schválení a významná změna se zapisuje s důvodem | Priorita: P1 | Závislosti: 22 | Ověření: Testy zápisu schválení a auditu; záznam vznikne při testovací akci
  - Poznámka po dokončení: Doplněno (12. 12. 2026): manager/audit.py: request_approval/decide_approval/has_approval a log_change zapisují approvals i change_log s důvodem, opakované rozhodnutí a neplatné typy odmítají. Testy tests/test_manager_audit.py prošly, ruff čistý.

- [x] 28. Zálohování databáze a ověřená obnova; záloha před každou migrací | Priorita: P1 | Závislosti: 22 | Ověření: Test obnovy na kopii databáze; postup v docs/
  - Poznámka po dokončení: Doplněno (12. 12. 2026): manager/backup.py: záloha přes SQLite backup API (atomický zápis), verify_database s kontrolou integrity, restore_database s bezpečnostní zálohou aktuální databáze; postup včetně cloudu v docs/zalohovani-databaze.md. Test obnovy na kopii prošel, ruff čistý.

## E. Implementace — Etapa 2: Opportunity Engine a schvalování

- [x] 29. Evidence klíčových slov (Keywords): výraz, jazyk, země, hledanost, konkurence, zdroj, období, datum měření | Priorita: P1 | Závislosti: 22 | Ověření: Testy CRUD a validace; záznam bez zdroje/data nelze uložit jako naměřený údaj
  - Poznámka po dokončení: Doplněno (12. 12. 2026): manager/opportunities.py add/list/update/delete_keyword — validace typu informace, naměřený údaj bez zdroje a data měření se odmítne, idempotentní aktualizace téhož měření. Testy tests/test_manager_opportunities.py prošly, celá sada 227 passed, ruff čistý.

- [x] 30. Evidence mikro-nik (Niches) a vazba na klíčová slova a výzkumné běhy | Priorita: P1 | Závislosti: 29 | Ověření: Testy vazeb; nika zobrazí svá slova a výzkumy
  - Poznámka po dokončení: Doplněno (12. 12. 2026): add_niche (idempotentní), link_keyword_to_niche, link_research_run_to_niche a niche_detail (slova, výzkumy, příležitosti). Test vazeb prošel, ruff čistý.

- [x] 31. Snapshoty konkurenčních listingů (Competitors, Competitor_Listings) z market_research včetně data pozorování | Priorita: P2 | Závislosti: 25 | Ověření: Testy importu snapshotu; historie ceny téhož listingu je dohledatelná
  - Poznámka po dokončení: Doplněno (12. 12. 2026): import_competitor_snapshots z dat market_research/Etsy API (obchod, cena s dělením amount/divisor, recenze, tagy, datum pozorování), idempotentní pro týž snapshot, competitor_price_history pro historii ceny. Test importu a historie prošel, ruff čistý.

- [x] 32. Bodovací model příležitostí 100 bodů (poptávka 25, konkurence 20, zisk 20, trend 15, odlišení 15, náročnost 5) s podklady každé složky | Priorita: P1 | Závislosti: 30 | Ověření: Jednotkové testy skóre na vzorových vstupech; chybějící vstup = označeno jako neznámé
  - Poznámka po dokončení: Doplněno (12. 12. 2026): score_idea — model 100 bodů (25/20/20/15/15/5), podklady a typ informace každé složky v score_evidence (migrace v2), neznámé složky v score_unknown a celkové skóre NULL, pásma doporučení dle dokumentu v2.0. Jednotkové testy prošly, ruff čistý.

- [x] 33. Fronta příležitostí v GUI seřazená podle skóre, s odůvodněním a stavem | Priorita: P1 | Závislosti: 32 | Ověření: Testy GUI (TestClient); pořadí odpovídá skóre
  - Poznámka po dokončení: Doplněno (12. 12. 2026): stránka /manager/opportunities (queries.opportunity_queue + šablona + navigace) — fronta seřazená podle skóre, neznámé skóre na konci, doporučení, neznámé složky, stav schválení výroby. Test TestClient prošel, ruff čistý.

- [x] 34. Schvalovací brána výroby: bez schválení majitele nelze příležitost převést do výroby | Priorita: P1 | Závislosti: 27, 33 | Ověření: Test: neschválená příležitost výrobu nespustí; schválení je v Approvals
  - Poznámka po dokončení: Doplněno (12. 12. 2026): transition_idea_to_production odmítne převod bez schválené brány production (PermissionError, stav se nemění); po schválení nastaví in_production, založí úlohu výroby idempotentně a zapíše change_log. Test brány prošel, ruff čistý.

- [x] 35. Evidence AI doporučení (AI_Recommendations) s podklady, předpoklady, mírou jistoty a označením typu informace | Priorita: P2 | Závislosti: 32 | Ověření: Testy zápisu doporučení; doporučení bez podkladů je označeno jako hypotéza
  - Poznámka po dokončení: Doplněno (12. 12. 2026): add/list_ai_recommendations — podklady, předpoklady, míra jistoty 0–1 a typ informace; doporučení bez podkladů se vždy označí jako hypotéza. Testy prošly, ruff čistý.

- [x] 36. Zařadit čtyři testovací produkty ze specifikace v1.0 do fronty příležitostí ke skórování (ne jako hotový plán) | Priorita: P2 | Závislosti: 33 | Ověření: Produkty jsou ve frontě se skóre, nebo s označením chybějících dat
  - Poznámka po dokončení: Doplněno (12. 12. 2026): seed_test_product_ideas zařadí European Budget Planner 2027, Wedding Planner Bundle, Small Business Manager a Wildflower Wedding Canva Kit do fronty se všemi složkami skóre neznámými (žádná vymyšlená hledanost/ceny), idempotentně. Test seedu a GUI fronty prošel, celá sada 227 passed, ruff čistý.

## F. Implementace — Etapa 3: ceny a ziskovost

- [x] 37. [MANUÁLNĚ] Potvrdit zemi platebního účtu a aktuální sazby poplatků Etsy pro Fee_Rates | Priorita: P1 | Závislosti: 22 | Ověření: Sazby zapsané se zdrojem a datem účinnosti
  - Poznámka po dokončení: Dokončeno 2026-12-12: majitel potvrdil zemi platebního účtu Česká republika, bez DIČ, listování v EUR. Sazby (oficiální stránky Etsy, ověřeno 12. 12. 2026): listing 0,20 USD, transakční 6,5 %, platební zpracování 4 % + 0,30 EUR, regulatorní 0 % (na ČR se nevztahuje, zapsáno výslovně), DPH na poplatcích 21 %. manager/pricing.py: CONFIRMED_FEE_RATES_CZ + seed_confirmed_fee_rates_cz idempotentně zapisuje do fee_rates se zdrojem a datem ověření 2026-12-12. Listing v USD se do EUR přepočte jen kurzem dodaným volajícím (fx_rates), bez kurzu kalkulátor odmítne počítat — kurz se nevymýšlí. Test seedu i kalkulace (10 EUR, kurz 0,90 jen v testu: poplatky 1,85, příspěvek 8,15).
- [x] 38. Tabulka Fee_Rates a kalkulace poplatků a čistého příspěvku z konfigurovatelných sazeb | Priorita: P1 | Závislosti: 37 | Ověření: Jednotkové testy kalkulace; ruční přepočet sedí; změna sazby bez zásahu do kódu
  - Poznámka po dokončení: Dokončeno 2026-12-12: manager/pricing.py: add_fee_rate (zdroj+datum účinnosti+země povinné), get_fee_rates a calculate s breakdownem (listing/transakční/platební/regulatorní/DPH z poplatků), zaokrouhlování HALF_UP na centy. Bez potvrzených sazeb MissingFeeRateError — chybějící sazba není nula, ani nulová sazba se neseeduje. Testy používají zjevně fiktivní sazby (skutečné sazby CZ později potvrzeny v bodu 37) a ruční přepočet sedí (10 EUR → poplatky 2,40, příspěvek 6,00 při nákladech 1,60). Změna sazby jen zápisem do fee_rates (test účinnosti).
- [x] 39. Evidence nákladů (Prices_Costs): licence, assety, software, reklama; opakované náklady | Priorita: P2 | Závislosti: 22 | Ověření: Testy evidence nákladů; náklad se projeví v čistém příspěvku
  - Poznámka po dokončení: Dokončeno 2026-12-12: Evidence nákladů v manager/pricing.py (add_cost/list_costs/total_costs): licence, asset, software, reklama, AI kredity, nástroj, čas; opakované náklady s obdobím (migrace v3: recurrence_period+note), násobení počtem období, náklady v jiné měně zvlášť bez přepočtu. calculate_for_listing projeví náklady produktu i listingu v čistém příspěvku (test).
- [x] 40. Simulace změny ceny a slevy u listingu včetně dopadu na čistý příspěvek | Priorita: P2 | Závislosti: 38 | Ověření: Testy simulace; předpoklady a neznámé položky jsou viditelné
  - Poznámka po dokončení: Dokončeno 2026-12-12: simulate_price_change + propose_price v manager/pricing.py: simulace nové ceny/slevy s dopadem na čistý příspěvek, předpoklady a neznámé (elasticita, konverze) ve výstupu; návrh ceny se ukládá jako AI doporučení (info_type calculation) s podklady. Test slevy 20 % sedí ručně. Skutečné sazby CZ potvrzeny později v bodu 37.
- [x] 41. Napojit doporučení ceny z market_research na kalkulaci (tržní cena vs. interní doporučená cena odděleně) | Priorita: P2 | Závislosti: 38 | Ověření: Test: doporučená cena se neprezentuje jako tržní průměr; medián má velikost vzorku
  - Poznámka po dokončení: Dokončeno 2026-12-12: price_recommendation v manager/pricing.py: tržní reference ze snapshotů konkurence (medián, p25/p75, velikost vzorku, data pozorování), doporučení z market_research a interní doporučená cena z nákladů+marže vždy odděleně s popisky — interní cena se neprezentuje jako tržní průměr (test). Brána změny ceny: propose_price zakládá čekající price_change, apply_price_change bez schválení majitele odmítne a nic nemění, schválení je jednorázové, zápis jen lokálně do listings+change_log, na Etsy se neprovádí (čeká na majitele/bod 18). Skutečné sazby CZ potvrzeny později v bodu 37.
## G. Implementace — Etapa 4: analytika a dashboard

- [x] 42. Import objednávek a položek (Orders, Order_Items) z exportu Shop Manageru a/nebo API podle oprávnění, idempotentně | Priorita: P1 | Závislosti: 3, 22 | Ověření: Testy importu na vzorovém exportu; opakovaný import nevytvoří duplicity
  - Poznámka po dokončení: Dokončeno 2026-12-12: manager/analytics.py import_orders + import_orders_csv (export Shop Manageru, aliasy hlaviček EN/CS): idempotentně podle etsy_receipt_id a external_key položky (migrace v4), vazba na listing přes etsy_listing_id/SKU, nevyřešené položky v reportu, chybějící částky zůstávají neznámé, osobní údaje kupujících se neimportují. Živé API čeká na bod 3. Testy importu i opakovaného importu bez duplicit na vzorovém exportu.
- [x] 43. Import návštěvnosti (Traffic_Analytics): visits, views, favorites, zdroje, období a zdroj dat | Priorita: P1 | Závislosti: 3, 22 | Ověření: Testy importu; každá metrika má zdroj, období a datum aktualizace
  - Poznámka po dokončení: Dokončeno 2026-12-12: import_traffic + import_traffic_csv: visits/views/favorites, zdroj návštěvnosti, období, povinný zdroj dat a datum importu; unikátnost včetně traffic_source (migrace v4 přetváří tabulku), chybějící metrika = neznámá, záporné hodnoty a neplatné období se přeskočí. Testy idempotence a dvou zdrojů návštěvnosti téhož období.
- [x] 44. Dashboard KPI: visits, views, favorites, orders, konverze, revenue, net contribution se zdrojem a obdobím | Priorita: P1 | Závislosti: 42, 43 | Ověření: Testy GUI; konverze ze shodných definic a období
  - Poznámka po dokončení: Dokončeno 2026-12-12: kpi_dashboard + GUI stránka /manager/analytics: visits, views, favorites, objednávky, konverze (jen z naměřených visits a objednávek za stejné období, jinak neznámá), revenue/čistý příjem/náklady/čistý příspěvek odděleně podle měny, zdroje a období, seznam neznámých položek včetně varování na překryv období. Testy KPI i GUI (TestClient).
- [x] 45. Týdenní report podle šablony dokumentu v2.0 bez ručního přepisování | Priorita: P2 | Závislosti: 44 | Ověření: Report vygenerován z testovacích dat; obsahuje KPI, experimenty, doporučení a úkoly
  - Poznámka po dokončení: Dokončeno 2026-12-12: weekly_report generuje markdown report z databáze bez ručního přepisování: KPI se zdroji a neznámými položkami, experimenty, doporučení s typem informace a jistotou, diagnostické hypotézy a otevřené úkoly. Test na vzorových datech ověřuje všechny sekce.
- [x] 46. Diagnostická pravidla (nízká návštěvnost, návštěvnost bez objednávek apod.) jako hypotézy, ne závěry | Priorita: P2 | Závislosti: 44 | Ověření: Testy pravidel na vzorových datech; výstup označen jako hypotéza
  - Poznámka po dokončení: Dokončeno 2026-12-12: diagnostics — pravidla chybí data / nízká návštěvnost / návštěvnost bez objednávek / oblíbené bez objednávek / listing s návštěvností bez prodeje; výstup vždy info_type=hypothesis s možnými příčinami a návrhem ověření, ne závěr. Testy pravidel na vzorových datech. Celá sada po dávce 243 passed, ruff čistý.
## H. Implementace — Etapa 5: experimenty, sezónnost, marketing

- [x] 47. Evidence experimentů: hypotéza, jedna změna, výchozí stav, metriky před/po, rozhodnutí | Priorita: P2 | Závislosti: 44 | Ověření: Testy evidence; experiment bez výchozího stavu nelze uzavřít
  - Poznámka po dokončení: Dokončeno 2026-12-12 (lokálně, bez pushe): manager/planning.py create_experiment/set_experiment_baseline/close_experiment/list_experiments — hypotéza a jedna změna povinné, metriky před/po jako JSON, rozhodnutí keep/revert/extend/inconclusive, delty číselných metrik; experiment bez výchozího stavu nelze uzavřít (test). Migrace v5 přidává status experimentu.

- [x] 48. Sezónní kalendář podle země se zpětnými výrobními a publikačními termíny | Priorita: P2 | Závislosti: 30 | Ověření: Testy výpočtu termínů; termíny se liší podle země
  - Poznámka po dokončení: Dokončeno 2026-12-12 (lokálně, bez pushe): seasonal_events (migrace v5) + seed_seasonal_events/add_seasonal_event/seasonal_calendar — obecně známé svátky a období pro CZ/DE/US/GB (Vánoce, Den matek/otců a další se liší podle země, Velikonoce computus), zpětné termíny výroby (výchozí předpoklad 45 dní) a publikace (30 dní) označené jako předpoklad, ne naměřená poptávka. Testy výpočtu termínů a rozdílů podle země.

- [x] 49. Marketingový plánovač obsahu (Campaigns, Content_Items) navázaný na listingy | Priorita: P3 | Závislosti: 47 | Ověření: Testy plánovače; obsah odkazuje na konkrétní listing
  - Poznámka po dokončení: Dokončeno 2026-12-12 (lokálně, bez pushe): create_campaign/plan_content/mark_content_published/list_planned_content — obsah povinně odkazuje na konkrétní listing (bez něj i s neexistujícím se odmítne), kanál se dědí z kampaně, vazba kampaně i obsahu na listing (migrace v5). Testy plánovače.

- [x] 50. Zápis výsledků obsahu zpět (prokliky, návštěvy) a vyhodnocení kanálů | Priorita: P3 | Závislosti: 49 | Ověření: Testy zápisu výsledků; report kanálů z testovacích dat
  - Poznámka po dokončení: Dokončeno 2026-12-12 (lokálně, bez pushe): record_content_results (prokliky, návštěvy, oblíbené, objednávky; zdroj měření povinný, záporné hodnoty se odmítají, neuvedené metriky zůstávají neznámé) a channel_report — součty jen z naměřených hodnot, neměřené položky zvlášť, konverze jen z naměřených návštěv a objednávek. Testy zápisu i reportu kanálů z testovacích dat.

## I. Implementace — Etapa 6: nové typy produktů a lokalizace

- [x] 51. Výrobní checklist a workflow pro PDF plánovače jako nový typ produktu | Priorita: P2 | Závislosti: 34, 44 | Ověření: Jeden plánovač projde tokem výzkum → skóre → schválení → výroba → kontrola kvality (offline test toku)
  - Poznámka po dokončení: 12. 12. 2026 lokálně, bez pushe: manager/product_types.py checklist PDF plánovače (výzkum, schválení, obsah, PDF export, kontrola kvality, dodávka, licence), migrace v6; offline test celého toku výzkum → skóre → schválení → výroba → kontrola kvality → ready v tests/test_manager_product_types.py.

- [x] 52. Workflow pro editovatelné šablony (Canva) včetně kontroly přístupového odkazu a instrukcí | Priorita: P2 | Závislosti: 51 | Ověření: Checklist test; nefunkční odkaz blokuje připravenost k listingu
  - Poznámka po dokončení: 12. 12. 2026 lokálně, bez pushe: checklist Canva šablony včetně instrukcí a záznamu kontroly přístupového odkazu (record_access_link, živě se nevolá); nefunkční/chybějící odkaz blokuje mark_ready, testováno offline.

- [x] 53. Workflow pro grafické prvky (PNG/SVG) včetně licenční evidence | Priorita: P3 | Závislosti: 51 | Ověření: Checklist test; bez licence nelze označit jako připraveno
  - Poznámka po dokončení: 12. 12. 2026 lokálně, bez pushe: checklist grafických prvků PNG/SVG; bez úplné licenční evidence (zdroj, licence, doklad, povolené použití) readiness blokuje a mark_ready odmítne, testováno offline.

- [~] 54. [MANUÁLNĚ] Lokalizace vítězných listingů do němčiny s lidskou kontrolou překladu | Priorita: P2 | Závislosti: 44 | Ověření: Kontrola majitelem zapsaná u listingu; ekonomika spočítána před publikací
  - Poznámka po dokončení: 12. 12. 2026 lokálně, bez pushe: offline část hotová — evidence lokalizace, brána lidské kontroly a ekonomiky před schválením (listing_localizations). Čeká na majitele: skutečný překlad vítězného listingu do němčiny a jeho lidská kontrola.

- [~] 55. [MANUÁLNĚ] Lokalizace do francouzštiny/nizozemštiny podle ověřené poptávky z dat | Priorita: P3 | Závislosti: 54 | Ověření: Rozhodnutí podložené daty z analytiky; lidská kontrola překladu
  - Poznámka po dokončení: 12. 12. 2026 lokálně, bez pushe: offline část hotová — fr/nl lokalizaci nelze založit bez podkladu o ověřené poptávce z analytiky. Čeká na majitele/data: rozhodnutí podle skutečné poptávky a lidská kontrola překladu.

- [x] 56. Historie verzí listingů (název, popis, tagy, cena) s možností návratu | Priorita: P2 | Závislosti: 23 | Ověření: Testy verzování; změna vytvoří novou verzi a záznam v Change_Log
  - Poznámka po dokončení: 12. 12. 2026 lokálně, bez pushe: listing_versions, update_listing_versioned a restore_listing_version (návrat jako nová verze, historie se nemaže), každá změna v Change_Log; testy verzování offline.

- [x] 57. Vynucení licenční evidence (Licenses_Assets): bez dokladu o licenci nelze publikovat | Priorita: P1 | Závislosti: 6, 22 | Ověření: Test: produkt bez licence neprojde bránou publikace
  - Poznámka po dokončení: 12. 12. 2026 lokálně, bez pushe: manager/publication.py — publikační brána vyžaduje úplnou licenční evidenci (zdroj, licence, doklad, povolené použití) i schválení publikace majitelem; bez licence neprojde ani se schválením, neúplný záznam blokuje s výčtem chybějících polí, mark_listing_published zapisuje jen lokální stav po průchodu bránou (živá aktivace bod 18). Testy offline.

## J. Implementace — Etapa 7: útlum Selenium a plné API

- [x] 58. Audit pokrytí úkonů oficiálním Etsy API vs. Selenium uploaderem | Priorita: P2 | Závislosti: 3, 18 | Ověření: Tabulka pokrytí v docs/; každý úkon má cestu API / ručně / výjimka
  - Poznámka po dokončení: 12. 12. 2026 lokálně, bez pushe: docs/audit-api-vs-selenium.md — tabulka pokrytí všech úkonů (API / ručně / výjimka). Závislost na manuálních bodech 3 (oprávnění objednávky/statistiky) a 18 (aktivace) výslovně zaznačena; audit samotný živé Etsy nevyžadoval.

- [x] 59. Převést zbývající běžné úkony uploaderu na oficiální API | Priorita: P2 | Závislosti: 58 | Ověření: Testy nových API cest offline; žádný běžný tok nevyžaduje Selenium
  - Poznámka po dokončení: 12. 12. 2026 lokálně, bez pushe: doplněna chybějící API cesta EtsyClient.update_listing (PATCH názvu, popisu, tagů, ceny, kategorie; stav touto cestou měnit nelze) s offline testy. Podle auditu žádný běžný tok Selenium nevyžaduje; živé ověření čeká na body 17/18.

- [x] 60. Podle rozhodnutí bodu 13 Selenium vyřadit, nebo ponechat jen zdokumentované výjimky s přijatým rizikem | Priorita: P2 | Závislosti: 13, 59 | Ověření: Stav odpovídá rozhodnutí; výjimky mají písemné zdůvodnění v docs/
  - Poznámka po dokončení: 12. 12. 2026 lokálně, bez pushe: podle rozhodnutí bodu 13 Selenium ponecháno jen jako zdokumentovaná výjimka v docs/audit-api-vs-selenium.md s přijatým rizikem. Stealth chování zablokováno: selenium-stealth odstraněn z kódu i requirements, žádný přepis UA, AutomationControlled ani lidské pauzy/pohyby. Využití fallbacku se měří (src/fallback_log.py, log s důvodem, souhrn pro rozhodnutí o vyřazení po ověření bodů 17/18).

- [~] 61. Pokud fallback zůstává: vyplnit src/selectors.json reálnými selektory přes Selector Recorder | Priorita: P3 | Závislosti: 60 | Ověření: Selektory nejsou prázdné; dry-run uploaderu projde
  - Poznámka po dokončení: 12. 12. 2026 lokálně, bez pushe: offline část hotová — stav zdokumentován v docs/audit-api-vs-selenium.md (selectors.json prázdný, uploader jede na výchozí selektory, dry-run validace CSV funguje bez prohlížeče). Čeká na majitele: vyplnění reálných selektorů přes Selector Recorder při živém přihlášení na Etsy.

## K. Testování

- [x] 62. Testovací strategie nové vrstvy: offline testy bez živých API, tmp_path/monkeypatch/TestClient podle vzorů repozitáře | Priorita: P1 | Závislosti: 22 | Ověření: Strategie v docs/; conftest dál blokuje živá API
  - Poznámka po dokončení: Strategie v docs/testovaci-strategie.md; conftest nově blokuje celou síť (socket), nejen Etsy klienta. Lokálně, bez pushe 12. 12. 2026.
- [x] 63. Testy idempotence importů a prevence duplicitních draftů | Priorita: P1 | Závislosti: 23, 42 | Ověření: python -m pytest tests — opakované operace nevytvoří duplicity
  - Poznámka po dokončení: Idempotence ověřena testy importů produktů/objednávek/návštěvnosti/sazeb a akceptačním tokem (úloha výroby, objednávka); duplicitní draft brání unikátní etsy_listing_id a brána publikace. Lokálně, bez pushe 12. 12. 2026.
- [x] 64. Testy migrací databáze včetně zálohy před migrací a obnovy | Priorita: P1 | Závislosti: 22 | Ověření: python -m pytest tests — migrace tam i obnova ze zálohy projdou
  - Poznámka po dokončení: Test migrace v1→aktuální se zálohou a zachováním dat přidán; záloha/obnova kryta test_manager_backup. Lokálně, bez pushe 12. 12. 2026.
- [x] 65. GUI smoke testy nových stránek řídicí vrstvy | Priorita: P2 | Závislosti: 26 | Ověření: python -m pytest tests — nové stránky vrací 200 a klíčové akce fungují
  - Poznámka po dokončení: GUI smoke: /manager, /manager/opportunities, /manager/analytics v test_manager_gui a test_manager_analytics (200 + filtry). Lokálně, bez pushe 12. 12. 2026.
- [x] 66. Bezpečnostní testy/kontroly: žádné tajemství v gitu ani databázi, schvalovací brány nelze obejít | Priorita: P1 | Závislosti: 21 | Ověření: Kontrola diffu + testy bran; nález = nový bod, ne tichá oprava
  - Poznámka po dokončení: Sken vzorů klíčů v sledovaných souborech + schéma bez polí pro tajemství + testy bran v akceptačním toku. Nález a oprava: import snapshotů konkurence padal, když byl shop řetězec místo dictu (manager/opportunities.py). Lokálně, bez pushe 12. 12. 2026.
- [x] 67. Akceptační test celého toku offline: výzkum → skóre → schválení → výroba (mock) → draft (mock) → měření | Priorita: P1 | Závislosti: 34, 44 | Ověření: python -m pytest tests — celý tok projde bez živých API
  - Poznámka po dokončení: Akceptační test celého toku v tests/test_manager_acceptance.py prochází offline. Lokálně, bez pushe 12. 12. 2026.
- [x] 68. Zaznamenat baseline testů a lintu před zahájením etapy 1 (počty testů, známé pády) | Priorita: P2 | Závislosti: žádné | Ověření: Baseline v docs/; porovnání po etapách je možné
  - Poznámka po dokončení: Baseline 199 testů a vývoj počtů po dávkách zaznamenán v docs/testovaci-strategie.md. Lokálně, bez pushe 12. 12. 2026.
## L. Dokumentace

- [x] 69. Aktualizovat README o řídicí vrstvu, nové stránky GUI a příkazy | Priorita: P2 | Závislosti: 26 | Ověření: README odpovídá skutečnému chování; odkazy fungují
  - Poznámka po dokončení: 12. 12. 2026 lokálně, bez pushe: README aktualizováno o řídicí vrstvu manager/, GUI stránky /manager, /manager/opportunities a /manager/analytics, příkazy (GUI, dry-run python -m src.uploader, offline testy/lint), brány, sazby CZ, zálohy a Selenium fallback bez stealth; odstraněny zastaralé pasáže o napodobování člověka/obcházení detekce; odkazy ověřeny skriptem (žádný rozbitý).

- [x] 70. Aktualizovat manual.md a setup.md při změně chování a instalace | Priorita: P2 | Závislosti: 26 | Ověření: Manuál a setup odpovídají kódu; ověřeno průchodem kroků
  - Poznámka po dokončení: 12. 12. 2026 lokálně, bez pushe: manual.md a setup.md aktualizovány (GUI a řídicí vrstva, brány a sazby CZ, API jako hlavní cesta, fallback bez stealth, instalace přes start.sh, .env/config mimo git, databáze a zálohy); opraven příkaz na python -m src.uploader a neexistující parametr --user-data-dir uploaderu; kroky ověřeny dry-runem (0 produktů, 0 problémů) a --help.

- [x] 71. Aktualizovat PROJECT_INSTRUCTION.md a AI-INSTRUKCE.md dohromady při změně pravidel/příkazů/stacku | Priorita: P2 | Závislosti: 22 | Ověření: Oba soubory konzistentní v jednom commitu
  - Poznámka po dokončení: 12. 12. 2026 lokálně, bez pushe: PROJECT_INSTRUCTION.md a AI-INSTRUKCE.md aktualizovány dohromady (manager/ a SQLite migrace, GUI stránky, brány a licence, sazby CZ, offline testy, Selenium fallback bez stealth, manuální body, nové dokumenty); jeden budoucí commit majitele je zahrne společně.

- [x] 72. Datový slovník: tabulky, pole, zdroje plnění a označování typu informace | Priorita: P3 | Závislosti: 8 | Ověření: Slovník v docs/; shoda se schématem bodu 8
  - Poznámka po dokončení: 12. 12. 2026 lokálně, bez pushe: docs/datovy-slovnik.md vygenerován proti skutečnému schématu manager/db.py po migracích v1–v6 (30 tabulek včetně schema_migrations): pole, typy, povinnost, vazby, zdroje plnění, jedinečnost a typy informací measured/observation/calculation/estimate/hypothesis/unknown.

- [x] 73. Provozní runbook: zálohy, obnova, rotace klíčů, řešení chyb uploadu a tokenu | Priorita: P2 | Závislosti: 19, 28 | Ověření: Runbook v docs/; obnova vyzkoušena podle něj
  - Poznámka po dokončení: 12. 12. 2026 lokálně, bez pushe: docs/provozni-runbook.md (zálohy, obnova, rotace klíčů jako manuální body 14–15, chyby uploadu/tokenu, fallback a selektory); obnova podle runbooku ověřena na dočasné kopii databáze včetně bezpečnostní zálohy a integrity ok. Závislost bodu 19 (cloud) zůstává otevřená, runbook ji výslovně označuje jako neověřenou.

- [x] 74. Verzování dokumentu systému: změny oproti v2.0 zapisovat jako novou verzi, ne přepisovat historii | Priorita: P3 | Závislosti: 2 | Ověření: Changelog dokumentu v docs/
  - Poznámka po dokončení: 12. 12. 2026 lokálně, bez pushe: docs/changelog-systemu.md se záznamy v1.0, v2.0, v2.1 a v2.2 (lokální etapy 5–7, testy a dokumentace) a pravidly dalšího verzování bez přepisování historie; manuální body a pracovní název čekající na majitele uvedeny.

## M. Nasazení a provoz

- [x] 75. Nasazení řídicí vrstvy lokálně vedle stávajícího GUI; ověření startu a diagnostiky | Priorita: P1 | Závislosti: 28, 67 | Ověření: GUI startuje, diagnostika bez kritických chyb; python -m pytest tests + ruff
  - Poznámka po dokončení: 12. 12. 2026 lokálně, bez pushe: řídicí vrstva běží vedle stávajícího GUI (python -m gui), stránky /manager, /manager/opportunities, /manager/analytics, /manager/monitoring; start a stránky ověřeny TestClientem v tests/test_manager_operations.py, postup v docs/nasazeni-a-monitoring.md. Celá sada 270 passed, ruff čistý. Nasazení na počítači majitele = pull + start, bez další instalace.

- [~] 76. Pravidelný zálohovací režim databáze a souborů do cloudu (Google Drive, případně OneDrive dle bodu 9) včetně kontroly obnovy | Priorita: P1 | Závislosti: 19, 28 | Ověření: Záloha existuje a obnova byla vyzkoušena; záznam v docs/
  - Poznámka po dokončení: 12. 12. 2026 lokálně, bez pushe: mechanismus hotový — manager/cloud_backup.py vytváří ověřitelný ZIP balíček (záloha DB + sklad + manifest se SHA-256, tajemství se vynechávají), verify_export_bundle kontroluje otisky i integritu DB, prune drží počet verzí, backup_due hlídá rytmus; postup v docs/cloudove-zalohy.md, testy offline. ZBÝVÁ NA MAJITELE: nastavit synchronizaci exportní složky v Google Drive/OneDrive a první kontrola stažení/obnovy z cloudu; kód sám nikam nenahrává.

- [x] 77. Provozní monitoring: diagnostika klíčů, tokenu, disku a stavu úloh v pravidelném rytmu | Priorita: P2 | Závislosti: 75 | Ověření: Diagnostická stránka funkční; kritické stavy jsou viditelné
  - Poznámka po dokončení: 12. 12. 2026 lokálně, bez pushe: manager/monitoring.py + stránka /manager/monitoring — offline kontroly databáze, úloh, čekajících schválení, stáří zálohy, disku a přítomnosti klíčů/tokenu (jen ano/ne); kritické stavy ✗, varování !; živé ověření klíčů dál dělá /diagnostics. Testy v tests/test_manager_operations.py, rytmus v docs/nasazeni-a-monitoring.md.

- [ ] 78. [MANUÁLNĚ] Zavést týdenní provozní rytmus: report, schválení, jeden experimentální krok | Priorita: P2 | Závislosti: 45 | Ověření: První týdenní report projednán a rozhodnutí zapsána
  - Poznámka po dokončení:

- [ ] 79. [MANUÁLNĚ] První publikace podle nového toku jen po schválení majitele a kontrole licence a ekonomiky | Priorita: P1 | Závislosti: 18, 34, 57 | Ověření: Publikovaný listing má schválení, licenci a kalkulaci v evidenci
  - Poznámka po dokončení:

- [ ] 80. [MANUÁLNĚ] Po prvních datech vyhodnotit baseline vs. skutečnost a upravit priority dalších etap | Priorita: P2 | Závislosti: 44, 79 | Ověření: Vyhodnocení v docs/; nové body zapsány do vyvoj.md
  - Poznámka po dokončení:

## N. Údržba

- [ ] 81. [MANUÁLNĚ] Pravidelně ověřovat pravidla Etsy, AI disclosure a dokumentaci API před publikacemi | Priorita: P2 | Závislosti: žádné | Ověření: Zápis ověření s datem v docs/
  - Poznámka po dokončení:

- [ ] 82. [MANUÁLNĚ] Pravidelně ověřovat limity free tarifů AI služeb a mít náhradní postup | Priorita: P3 | Závislosti: 4 | Ověření: Zápis s datem; náhradní postup v runbooku
  - Poznámka po dokončení:

- [~] 83. Aktualizace závislostí po jedné, s testy a lintem po každé změně | Priorita: P3 | Závislosti: žádné | Ověření: python -m pytest tests + ruff check . --select E9,F63,F7,F82 po každé aktualizaci
  - Poznámka po dokončení: 12. 12. 2026 lokálně, bez pushe: audit závislostí v docs/aktualizace-zavislosti.md — nainstalované verze odpovídají requirements.txt, selenium-stealth odstraněn záměrně (bod 60). Piny selenium/pandas/pillow/numpy jsou starší; povýšení po jedné s testy+lintem a ručním proklikem GUI (bod 20) na počítači majitele, do té doby se funkční kombinace nemění. Bod je průběžný, zůstává [~].

- [~] 84. Úklid vyvoj.md a opravy-todo.md: hotové body archivovat podle konvence projektu, historii ponechat v gitu | Priorita: P3 | Závislosti: žádné | Ověření: Seznamy obsahují jen otevřené body; statistika sedí
  - Poznámka po dokončení: 12. 12. 2026 lokálně, bez pushe: opravy-todo.md uklizen podle konvence (hotový bod o smazaném draftu odstraněn, statistika 11 otevřených, datum aktualizováno). vyvoj.md zatím ponechán celý včetně hotových bodů a poznámek — archivace až po pushi a kontrole majitele, aby šla dávková historie ověřit; statistika níže sedí s počty stavů. Vylepšení 9 (12. 12. 2026): zastaralé poznámky bodů 38/40/41 o sazbách opraveny, výjimky ze závislostí zapsány do pravidel souboru.

- [ ] 85. Retrospektiva po každé etapě: co fungovalo, co změnit, nové body do vyvoj.md | Priorita: P3 | Závislosti: 80 | Ověření: Retrospektiva v docs/; nové body mají prioritu a závislosti
  - Poznámka po dokončení:

- [x] 86. Neověřená vazba na Etsy z metadat: importované etsy_listing_id označit jako neověřené, hlásit podezřele sekvenční ID, sjednotit stavy sklad/import/sync a blokovat duplicitní nahrání i u vazby jen z databáze/registru | Priorita: P1 | Závislosti: 1, 23 | Ověření: python -m pytest tests (tests/test_listing_links.py) + ruff check . --select E9,F63,F7,F82
  - Poznámka po dokončení: 14. 12. 2026 lokálně, bez pushe a bez živého Etsy: migrace v8 (listings.link_verified_at/link_source, existující vazby = metadata_import bez URL), importer hlásí unverified_etsy_link a suspicious_sequential_listing_ids (řada 3+ ID), GUI /manager i detail/sklad zobrazují „neověřená vazba na Etsy – ověřit proti Etsy, nenahrávat znovu“, produkt s vazbou jen v databázi/registru není „nový“ (nesrovnalost) a nahrání/aktivace je blokovaná, sync nalezený listing ověří (etsy_sync, obnoví ID i do metadat) a při úplném stažení nenalezený ověření zruší, skutečné vytvoření draftu přes API vazbu ověří (api_upload). Původ sekvenčních ID z importu majitele: listing_data.json lokálního skladu, ne kód/seed/repozitář. Ověření skutečných ID na Etsy zůstává na majiteli (body 1 a 5).

- [x] 87. Bezpečné odstranění chybné neověřené vazby na Etsy z detailu produktu (metadata se zálohou, registr, databáze, change_log; ověřenou vazbu odstranit nelze) | Priorita: P1 | Závislosti: 86 | Ověření: python -m pytest tests (tests/test_remove_unverified_link.py) + ruff check . --select E9,F63,F7,F82
  - Poznámka po dokončení: 15. 12. 2026 lokálně, bez pushe a bez živého Etsy: majitel zvolil jen odstranění chybných ID (bez převzetí aktivních listingů). GUI akce v detailu produktu s potvrzením checkboxem a CSRF jako ostatní POST; manager.listing_links.remove_unverified_link maže listing_id/state/url z listing_data.json atomicky po záloze listing_data.json.bak-<čas>, záznam SKU z data/listing_registry.json atomicky a vynuluje vazbu v listings včetně záznamu do change_log. Ověřená vazba (link_verified_at) i nečitelná databáze akci odmítnou bez změn. Na Etsy se nic nemaže; po odstranění je produkt „nový“ a lze ho znovu nahrát jako draft. Použití na produkty SP-261123-02-B a SP-261123-04-B je na majiteli po pushi a git pull.

## Statistika

- Celkem bodů: 87
- P1: 42
- P2: 34
- P3: 11
- [MANUÁLNĚ]: 16
- [ČEKÁ NA ROZHODNUTÍ UŽIVATELE]: 0 (body 7, 9 a 13 rozhodnuty 12. 12. 2026)
- Stav k 15. 12. 2026: hotovo [x] 65, rozpracováno [~] 9, otevřeno [ ] 13
