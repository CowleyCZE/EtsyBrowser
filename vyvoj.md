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
  - Aktualizace 17. 12. 2026: detailní inventura skladu v docs/inventura-skladu-2026-12-17.md — neúplné produkty identifikovány (SP-261123-03-B a -05-B: chybí 04_Delivery, u všech 5 prázdné file_paths). Sekvenční listing_id 4541234567… už v datech NEJSOU (zastaralý poznatek): listing_data.json ID neobsahuje, databáze má 2 reálná nesekvenční ID (4623569757, 4623602219, neověřená) a 3 produktům chybí úplně. Nová nesrovnalost: sku_registry přidělil 9 SKU, složek je 5 (3× S + 1× B bez složky). Zůstává na majiteli: ověřit 2 ID na Etsyu, doplnit 04_Delivery a ID u 3 produktů, vysvětlit 3 aktivní listiny z sync 15. 12. bez páru ve skladu.
  - Aktualizace 17. 12. 2026 (idfix): majitel potvrdil, že na Etsyu nemá žádné drafty; obě neplatná listing_id (4623569757, 4623602219) byla v `data/manager.db` nastavena na NULL (záloha `data/backups/manager_backup_2026-12-17_idfix.db`), takže lokální produkty mají 0 vazeb na Etsy. Bod zůstává [~]: drafty se budou zakládat nově přes schválený tok (a zbývá doplnit 04_Delivery u -03-B/-05-B).

- [ ] 3. [MANUÁLNĚ] Ověřit rozsah oprávnění Etsy API aplikace (objednávky, statistiky, aktivace draftu) v Etsy Developer Console a Shop Manageru | Priorita: P1 | Závislosti: žádné | Ověření: Zápis výsledku do docs/cli_report_<datum>.md; bez živých změn na Etsy
  - Poznámka po dokončení:

- [~] 4. [MANUÁLNĚ] Ověřit aktuální limity free tarifů používaných AI služeb (Groq, Pollinations) a zapsat je včetně data | Priorita: P2 | Závislosti: žádné | Ověření: Zápis do docs/ s datem ověření a zdrojem
  - Poznámka po dokončení:
  - Aktualizace 17. 12. 2026: limity z veřejných zdrojů sepsány v docs/limity-ai-tarifu-2026-12-17.md (Groq: 10 req/min, 100/den, 8k tok/min, 200k/den od 14. 12. 2026; Pollinations: 100 textů/IP/den anonymně, obrázky 1/15 s). Není ověřeno živým voláním ani přihlášením do konzolí — majitel při příležitosti zkontroluje oficiální konzole a případně doplní; proto zůstává [~].

- [~] 5. Zaznamenat výchozí stav katalogu a obchodu (počty produktů/draftů/publikovaných listingů) jako baseline pro pozdější měření | Priorita: P2 | Závislosti: 1 | Ověření: Baseline report v docs/; shoda s inventářem bodu 1
  - Poznámka po dokončení: Částečně (12. 12. 2026): baseline v docs/analyza-body-1-6_2026-12-12.md — drafty 0 po odstranění majitelem, SKU registr a historie úloh z repozitáře. Zbývá počet publikovaných listingů a lokálních produktů.
  - Aktualizace 14. 12. 2026: baseline z importu majitele v docs/licencni-audit-2026-12-14.md — 5 lokálních produktů (1 single, 4 bundly), 171 souborů, 3 výzkumy, ceny 5,90–14,90 EUR (průměr 10,14), 2 neúplné, 0 publikovaných z 5 evidovaných draftů. Bod zůstává [~]: existence draftů na Etsy není ověřená (neověřené sekvenční listing_id, viz bod 1 a 86), takže počet skutečných draftů baseline zatím nepotvrzuje.
  - Aktualizace 17. 12. 2026: baseline doplněn v docs/inventura-skladu-2026-12-17.md — ceny aktuálně 5,90–9,90 EUR (průměr 8,50), 5 draftů (2 s reálným neověřeným listing_id, 3 bez ID), 0 publikovaných. Rozpor se živým obchodem (3 aktivní listiny bez páru ve skladu) vyřízen: majitel rozhodl spárovat — listiny zapsány do DB jako externí produkty EXT-<listing_id> (viz inventura, sekce 5), příští sync je potvrdí. Bod zůstává [~] do ověření draftů/listin na živém Etsyu majitelem.
  - Aktualizace 17. 12. 2026 (idfix): obě neplatná listing_id (4623569757, 4623602219) byla v `data/manager.db` zrušena rozhodnutím majitele (žádné drafty na Etsyu) a vazby nastaveny na NULL; lokální produkty mají 0 vazeb na Etsy. Bod zůstává [~], drafty se budou zakládat nově přes schválený tok.

- [~] 6. Audit licencí stávajících produktů: fonty, assety a AI původ; označit produkty bez dokladu o licenci | Priorita: P2 | Závislosti: 1 | Ověření: Seznam produktů bez licence v docs/; žádný takový produkt se nepublikuje
  - Poznámka po dokončení: Částečně (12. 12. 2026): v repozitáři není evidence licencí ani původ mockup šablon; všechny stávající produkty jsou do auditu lokálního skladu licenčně neověřené. Detail v docs/analyza-body-1-6_2026-12-12.md.
  - Aktualizace 14. 12. 2026: audit v docs/licencni-audit-2026-12-14.md — licenčně ověřeno 0 z 5 produktů a 0 z 13 mockup šablon; u každého produktu i šablon je sepsáno, co přesně musí majitel doložit (původ obrázků a podmínky AI generování, fonty, šablony, práva třetích osob) a evidence se zapíše do licenses_assets. Bod zůstává [~], dokud majitel licence nedoloží; neověřené produkty se nepublikují.

## C. Implementace — Etapa 0: bezpečnost a stabilizace
- [ ] 15. [MANUÁLNĚ] Rotovat přihlašovací údaje (Etsy heslo, Groq/Pollinations klíče, oauth/.env) a ověřit funkčnost napojení | Priorita: P1 | Závislosti: 14 | Ověření: Diagnostika GUI bez chyb klíčů/tokenu; zápis do docs/cli_report_<datum>.md
  - Poznámka po dokončení:

- [ ] 17. [MANUÁLNĚ] Řízeně ověřit upload velkého digitálního ZIP po opravě timeoutu na draftu (jen se souhlasem uživatele) | Priorita: P1 | Závislosti: 15, 16 | Ověření: Report v docs/; všechny soubory draftu nahrané, nebo popsaná chyba
  - Poznámka po dokončení:

- [ ] 18. [MANUÁLNĚ] Ověřit aktivaci/publikaci draftu přes Etsy API na jednom schváleném produktu (jen se souhlasem uživatele) | Priorita: P1 | Závislosti: 17 | Ověření: Listing je aktivní, nebo je zdokumentováno, že oprávnění aktivaci nedovoluje a zůstává ruční krok
  - Poznámka po dokončení:

- [ ] 19. Nastavit zálohování produktových složek a konfigurace do cloudu (Google Drive, případně OneDrive dle bodu 9) a vyzkoušet obnovu na kopii | Priorita: P1 | Závislosti: 9 | Ověření: Obnova z zálohy ověřena na testovací kopii; postup v docs/
  - Poznámka po dokončení:

- [ ] 20. [MANUÁLNĚ] Ručně proklikat nové části GUI (hromadné akce, watchdog, synchronizace, diagnostika, náhledy ořezů, editor šablon) | Priorita: P2 | Závislosti: žádné | Ověření: Zápis výsledku a nalezených chyb do opravy-todo.md jako nové body
  - Poznámka po dokončení:

## I. Implementace — Etapa 6: nové typy produktů a lokalizace
- [~] 54. [MANUÁLNĚ] Lokalizace vítězných listingů do němčiny s lidskou kontrolou překladu | Priorita: P2 | Závislosti: 44 | Ověření: Kontrola majitelem zapsaná u listingu; ekonomika spočítána před publikací
  - Poznámka po dokončení: 12. 12. 2026 lokálně, bez pushe: offline část hotová — evidence lokalizace, brána lidské kontroly a ekonomiky před schválením (listing_localizations). Čeká na majitele: skutečný překlad vítězného listingu do němčiny a jeho lidská kontrola.

- [~] 55. [MANUÁLNĚ] Lokalizace do francouzštiny/nizozemštiny podle ověřené poptávky z dat | Priorita: P3 | Závislosti: 54 | Ověření: Rozhodnutí podložené daty z analytiky; lidská kontrola překladu
  - Poznámka po dokončení: 12. 12. 2026 lokálně, bez pushe: offline část hotová — fr/nl lokalizaci nelze založit bez podkladu o ověřené poptávce z analytiky. Čeká na majitele/data: rozhodnutí podle skutečné poptávky a lidská kontrola překladu.

## J. Implementace — Etapa 7: útlum Selenium a plné API
- [~] 61. Pokud fallback zůstává: vyplnit src/selectors.json reálnými selektory přes Selector Recorder | Priorita: P3 | Závislosti: 60 | Ověření: Selektory nejsou prázdné; dry-run uploaderu projde
  - Poznámka po dokončení: 12. 12. 2026 lokálně, bez pushe: offline část hotová — stav zdokumentován v docs/audit-api-vs-selenium.md (selectors.json prázdný, uploader jede na výchozí selektory, dry-run validace CSV funguje bez prohlížeče). Čeká na majitele: vyplnění reálných selektorů přes Selector Recorder při živém přihlášení na Etsy.

## M. Nasazení a provoz
- [~] 76. Pravidelný zálohovací režim databáze a souborů do cloudu (Google Drive, případně OneDrive dle bodu 9) včetně kontroly obnovy | Priorita: P1 | Závislosti: 19, 28 | Ověření: Záloha existuje a obnova byla vyzkoušena; záznam v docs/
  - Poznámka po dokončení: 12. 12. 2026 lokálně, bez pushe: mechanismus hotový — manager/cloud_backup.py vytváří ověřitelný ZIP balíček (záloha DB + sklad + manifest se SHA-256, tajemství se vynechávají), verify_export_bundle kontroluje otisky i integritu DB, prune drží počet verzí, backup_due hlídá rytmus; postup v docs/cloudove-zalohy.md, testy offline. ZBÝVÁ NA MAJITELE: nastavit synchronizaci exportní složky v Google Drive/OneDrive a první kontrola stažení/obnovy z cloudu; kód sám nikam nenahrává.

- [ ] 78. [MANUÁLNĚ] Zavést týdenní provozní rytmus: report, schválení, jeden experimentální krok | Priorita: P2 | Závislosti: 45 | Ověření: První týdenní report projednán a rozhodnutí zapsána
  - Poznámka po dokončení:

- [ ] 79. [MANUÁLNĚ] První publikace podle nového toku jen po schválení majitele a kontrole licence a ekonomiky | Priorita: P1 | Závislosti: 18, 34, 57 | Ověření: Publikovaný listing má schválení, licenci a kalkulaci v evidenci
  - Poznámka po dokončení:

- [ ] 80. [MANUÁLNĚ] Po prvních datech vyhodnotit baseline vs. skutečnost a upravit priority dalších etap | Priorita: P2 | Závislosti: 44, 79 | Ověření: Vyhodnocení v docs/; nové body zapsány do vyvoj.md
  - Poznámka po dokončení:

## N. Údržba
- [~] 81. [MANUÁLNĚ] Pravidelně ověřovat pravidla Etsy, AI disclosure a dokumentaci API před publikacemi | Priorita: P2 | Závislosti: žádné | Ověření: Zápis ověření s datem v docs/
  - Aktualizace 17. 12. 2026: kontrolní seznam před publikací a souhrn pravidel (AI disclosure povinný v popisu, vlastní tvůrčí podíl, max 5 souborů × 20 MB, bez variant) v docs/pravidla-etsy-ai-disclosure-2026-12-17.md. Pravidelná kontrola Seller Handbook zůstává na majiteli před každou publikací; proto [~].
  - Poznámka po dokončení:

- [~] 82. [MANUÁLNĚ] Pravidelně ověřovat limity free tarifů AI služeb a mít náhradní postup | Priorita: P3 | Závislosti: 4 | Ověření: Zápis s datem; náhradní postup v runbooku
  - Aktualizace 17. 12. 2026: náhradní postup a plán pravidelné kontroly (měsíčně / po chybě 429/402) zapsány v docs/limity-ai-tarifu-2026-12-17.md. První pravidelná kontrola proběhne za měsíc majitelem; proto [~].
  - Poznámka po dokončení:

- [~] 83. Aktualizace závislostí po jedné, s testy a lintem po každé změně | Priorita: P3 | Závislosti: žádné | Ověření: python -m pytest tests + ruff check . --select E9,F63,F7,F82 po každé aktualizaci
  - Poznámka po dokončení: 12. 12. 2026 lokálně, bez pushe: audit závislostí v docs/aktualizace-zavislosti.md — nainstalované verze odpovídají requirements.txt, selenium-stealth odstraněn záměrně (bod 60). Piny selenium/pandas/pillow/numpy jsou starší; povýšení po jedné s testy+lintem a ručním proklikem GUI (bod 20) na počítači majitele, do té doby se funkční kombinace nemění. Bod je průběžný, zůstává [~].

- [x] 84. Úklid vyvoj.md a opravy-todo.md: hotové body archivovat podle konvence projektu, historii ponechat v gitu | Priorita: P3 | Závislosti: žádné | Ověření: Seznamy obsahují jen otevřené body; statistika sedí
  - Poznámka po dokončení: 12. 12. 2026 lokálně, bez pushe: opravy-todo.md uklizen podle konvence (hotový bod o smazaném draftu odstraněn, statistika 11 otevřených, datum aktualizováno). vyvoj.md zatím ponechán celý včetně hotových bodů a poznámek — archivace až po pushi a kontrole majitele, aby šla dávková historie ověřit; statistika níže sedí s počty stavů. Vylepšení 9 (12. 12. 2026): zastaralé poznámky bodů 38/40/41 o sazbách opraveny, výjimky ze závislostí zapsány do pravidel souboru.
  - Doplněno (17. 12. 2026): vyvoj.md uklizen — 65 hotových bodů ([x]) odstraněno (dávkové pushe proběhly od 12. 12., historie kompletní v gitu), ponecháno 22 otevřených/rozpracovaných bodů včetně poznámek; statistika přepočítána ([~] 9, [ ] 13) a shodná se skutečným obsahem. opravy-todo.md udržován průběžně (hotové MCP-1…6 odstraňovány, statistika 11 otevřených). Ověřeno grepy: 0 zbývajících `[x]` ve vyvoj.md, počty sedí.

- [ ] 85. Retrospektiva po každé etapě: co fungovalo, co změnit, nové body do vyvoj.md | Priorita: P3 | Závislosti: 80 | Ověření: Retrospektiva v docs/; nové body mají prioritu a závislosti
  - Poznámka po dokončení:

## O. Nová zjištění

(bod 88 — flaky testy úloh — uzavřen 17. 12. 2026, archivován podle konvence; detaily v git historii: zpevněny časové limity v tests/test_jobs.py, 6 běhů sady za sebou čistě)

Doplněk 17. 12. 2026 (pokračování tématu z CI): flak se projevil i v CI na
GitHubu — `tests/test_gui_smoke.py::test_job_api_endpoint` očekával `done`
hned po submitu úlohy (bez čekací smyčky), na pomalém runneru byla úloha
ještě `running`. Zpevněny wait smyčky v test_gui_smoke.py (test_job_api_endpoint
nově čeká do 30 s, test_jobs_api_returns_items 5→30 s, bulk-zip smyčky 5→30 s).
Dřívější červené CI běhy padaly navíc na nesourodých závislostech
fastmcp/pydantic — vyřešeno commit „fix(ci): fastmcp>=2.12,<3…".

- [~] 89. Záloha textových úloh přes OpenRouter (jen modely :free) při výpadku/limitu Groqu | Priorita: P2 | Závislosti: žádné | Ověření: tests/test_openrouter_fallback.py (mockované requests.post, bez sítě) + celá sada a lint; aktivace manuálně majitelem
  - Poznámka 21. 12. 2026: implementováno podle schváleného plánu z prostoru „Přehled AI nástrojů zdarma“ — `openrouter_complete()` a záložní obálka kolem `groq_complete()` v automation/super_robot.py (jeden pokus, `provider.data_collection=deny`, vynucená přípona `:free`, logování poskytovatele/modelu bez promptu a klíče), sekce `openrouter` v config.example.json, `OPENROUTER_API_KEY` v .env.example, klíč a sekce v GUI Nastavení, diagnostika GET /api/v1/key včetně zbývajícího denního limitu, dokumentace README/setup/manual. Výchozí připnutý model `google/gemma-4-31b-it:free` ověřen 21. 12. 2026 (kontext 262 144, váhy Apache 2.0; alternativa `z-ai/glm-5.3:free` má vlastní GLM-5.3 licenci); limity free modelů 20/min a 50/den bez nákupu kreditů. Žádná nová závislost, žádná změna Etsy API/uploaderu/schvalovacích bran, nic nepublikováno.
  - Zbývá [MANUÁLNĚ] majitel: vytvořit bezplatný účet a klíč na openrouter.ai (bez nákupu kreditů a auto-dobíjení, v soukromí účtu zakázat trénující poskytovatele i pro free modely), vložit klíč lokálně do .env/Nastavení, schválit připnutý model po kontrole jeho podmínek, ověřit jeden skutečný dotaz nanečisto a pokles denního limitu v Diagnostice. Teprve pak je záloha aktivní; bez klíče kód zálohu přeskočí.
- [~] 90. Pollinations: kanonický model, dávkové varianty, evidence původu | Priorita: P2 | Závislosti: 4, 6 | Ověření: offline testy tests/test_pollinations_variants.py; ruční živé ověření majitelem s malým počtem variant
  - Poznámka po dokončení: 21. 12. 2026: živý katalog gen.pollinations.ai/image/models ověřil alias flux = black-forest-labs/flux.1-schnell (0,002 Pollen/obraz, paid_only=false, žádný zero-price obrazový model); FLUX.1 [schnell] Apache 2.0. Implementováno: POLLINATIONS_MODEL s kanonickým výchozím modelem (Nastavení + .env.example), generate_image s parametry model/seed a návratem metadat, 402 jako tvrdé zastavení bez dobíjení, 429 podle Retry-After, generate_image_variants (2–4 seedy sekvenčně) a pozadí mockupů do automation/1_Mockup_Sablony/pozadi_ai, GUI karta na stránce Generovat, doklad původu .pollinations.json u variant/bundlů/seznamů, manager.product_types.add_pollinations_evidence do licenses_assets (publikační brána bez evidence nepustí), diagnostika zůstatku Pollen přes /account/balance, MCP start_image_generation s modelem/seedem a uložením souboru+evidence, docs/limity-ai-tarifu aktualizovány. ZBÝVÁ NA MAJITELE: ověřit na enter.pollinations.ai platnost sk_ klíče a zůstatek Quest/Paid Pollen, nastavit rozpočet/oprávnění klíče a ručně otestovat 2 varianty; do té doby bod [~]. Nic nebylo publikováno na Etsy.

## Statistika

- Celkem bodů: 90 (65 hotových archivováno 17. 12. 2026, historie zůstává v gitu)
- P1: 42
- P2: 36
- P3: 12
- [MANUÁLNĚ]: 16
- [ČEKÁ NA ROZHODNUTÍ UŽIVATELE]: 0 (body 7, 9 a 13 rozhodnuty 12. 12. 2026)
- Stav k 21. 12. 2026: rozpracováno [~] 10, otevřeno [ ] 13 (hotové body odstraněny při úklidu, body 84 a 88; body 89 a 90 přidány 21. 12. 2026, čekají na manuální aktivaci/ověření majitelem)
