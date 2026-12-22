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

## P. Audit funkcí 22. 12. 2026 — bezpečnost a brány

Zdroj: kompletní audit mainu `0f5716a` (GUI 75 rout, MCP 46 nástrojů,
manager/automation/src/oauth, testy/CI/dokumentace), záznam
v docs/audit-funkci-2026-12-22.md. Testy při auditu: 440 passed,
ruff (E9,F63,F7,F82) čistý — nálezy níže testy nekryjí, proto mají
vlastní ověření. Body 91–119 jsou jediný zdroj pravdy pro nálezy
auditu; opravy-todo.md na ně jen odkazuje, aby nevznikly duplicity.

- [ ] 91. [MANUÁLNĚ] Zneplatnit uniklý API klíč geminigen.ai z automation/debug_gemini_curl.py (ve veřejném repu od commitu 00440b3, hodnota se sem nepíše) a rozšířit o něj rotaci bodu 15 | Priorita: P1 | Závislosti: 15 | Ověření: starý klíč poskytovatel odmítne; zápis bez hodnoty klíče do docs/
  - Poznámka po dokončení:
- [~] 92. Odstranit debug skripty s klíčem a vypnutým TLS (verify=False), nebo je převést na .env + verify=True + __main__ guard; přidat sken tajemství (gitleaks) do CI nad stromem i historií | Priorita: P1 | Závislosti: 91 | Ověření: grep vzorů klíčů v repu = 0; CI sken zelený i na záměrně vloženém falešném klíči v testovací větvi
  - Poznámka 22. 12. 2026: debug skripty převedeny na bezpečné (klíč jen z .env — GEMINI_GEN_API_KEY/POLLINATIONS_API_KEY, verify=True, timeout, __main__ guard, import nic nespouští), GEMINI_GEN_API_KEY doplněn prázdný do .env.example. Gitleaks 8.24.2 v CI (job secret-scan, checkout fetch-depth 0, pinovaný SHA-256 tarballu, sken stromu i historie s .gitleaks.toml vč. vlastního pravidla hardcoded-api-key-assignment, protože výchozí pravidla historický klíč minula). Rozhodnutí: historické nálezy (uniklý geminigen klíč z bodu 91 + falešná testovací hodnota) jsou v .gitleaksignore přesnými fingerprinty s komentářem — CI není trvale červené ani se nálezy nezametají plošnou výjimkou; nový klíč kdekoli jinde sken zastaví. Po rotaci bodu 91 (a případném přepsání historie) fingerprinty odstranit. Ověřeno lokálně: gitleaks strom i historie no leaks (exit 0), záměrně vložený falešný klíč mimo repo chycen (exit 1), grep vzorů klíčů v pracovním stromu 0; testy tests/test_audit_batch_92_101.py. CI na GitHubu zatím neběželo: .github/workflows/ci.yml se secret-scan jobem nelze pushnout přes GitHub App (403, chybí workflow oprávnění), majitel ho přidá ručně z připraveného souboru; teprve pak bod 92 uzavřít i v CI.
- [x] 93. Kalibrační server run_config_server (super_robot.py:2802) poslouchá na 0.0.0.0:8000 bez autentizace a servíruje soubory z automation/ vč. POST /save_config bez validace — odstranit (nahrazuje GUI editor šablon, GUI-9) nebo bind jen 127.0.0.1, GET jen mereni.html, validace corners a limit těla | Priorita: P1 | Závislosti: žádné | Ověření: test odmítne GET jiného souboru i POST s neplatnými corners; ss -ltn ukazuje jen loopback, nebo server v kódu není
  - Poznámka 22. 12. 2026: run_config_server z automation/super_robot.py odstraněn vč. importů http.server/socketserver/webbrowser a položky CLI menu (odkaz na GUI editor /mockups/editor, archivace přečíslována). Grep v Python kódu: run_config_server/save_config už není; GUI editor šablon dál funguje (testy). data/mereni.html se v této dávce nemaže (snapshot push neumí mazání).
- [x] 94. Selenium cesta publikuje bez publikační brány: src/uploader.py při publish_listings=true kliká Publish bez licence/schválení a src/fill_csv.py generuje CSV se state=active — vynutit stejnou bránu jako API cesta, nebo z fallbacku publikaci odstranit (jen draft) a CSV výchozí state=draft | Priorita: P1 | Závislosti: 57, 61 | Ověření: test publish_listings=true u produktu bez licence/schválení = odmítnuto; vygenerované CSV má draft
  - Poznámka 22. 12. 2026: Selenium publikace odstraněna — check_publish_config odmítne publish_listings=true před driverem/přihlášením (upload_single_product, run_bulk_upload vč. dry-run, run_single_upload), publikační větev i selektory Publish pryč, ukládá se vždy jen Save as draft; fill_csv výchozí state=draft a vstupní active se nepřenese. Testy obojího v tests/test_audit_batch_92_101.py; README/manual aktualizovány.
- [x] 95. Brány Etsy API fail-closed: create_listing bez sku bránu neobejde, whitelist polí a odmítnutí state v datech, chybějící manager DB při existujícím skladu/registru akce blokuje (ne fail-open), brána i pro upload obrázků/souborů; rozhodování schválení vázat na ověřenou identitu volající vrstvy místo řetězce decided_by="owner" a atomický UPDATE s podmínkou pending | Priorita: P1 | Závislosti: žádné | Ověření: testy create bez sku / se state=active / bez DB = odmítnuto; AI/MCP cesta decide odmítne; souběžné decide projde právě jednou
  - Poznámka 22. 12. 2026: brány fail-closed. create_listing: SKU povinné (parametr nebo data sku jen pro bránu, konflikt/prázdné odmítnuto bez HTTP), whitelist CREATABLE_LISTING_FIELDS, state i neznámé pole odmítnou celé volání, vstup se nemutuje. Chybějící/prázdná manager DB při evidenci ve skladu/registru blokuje (PermissionError, DB se nezakládá); produkt jen ve skladu/registru blokuje do importu; zcela neevidovaný projde s varováním. Upload obrázků/souborů má stejnou bránu před čtením souboru i HTTP (sku parametr, nesoulad vlastníka blokuje); schválení výroby/publikace se při create/upload nespotřebovává (spotřebuje ho až publikace), takže legitimní tok create → upload i retry projdou a po publikaci je potřeba nové schválení — zdůvodnění toku. decide_approval vázáno na opaque OwnerAuthority z GUI routy (localhost+CSRF), řetězec decided_by odstraněn, atomický UPDATE s podmínkou pending v jedné transakci s auditem; MCP decide nástroj neexistuje a zápisové MCP nástroje bez DB soubor nezakládají. Hranice poctivě: v rámci procesu není capability kryptografická, skutečnou hranicí je absence decide v MCP a budoucí scopes bodu 110. Testy vč. souběžného decide právě jednou.
- [x] 96. Licenční brána ověřuje obsah, ne jen vyplněnost: existence proof souboru, povolené hodnoty allowed_use (komerční prodej), vazba dokladu na konkrétní assety; publication_blockers rozšířit o nahrané digitální soubory, cenu a readiness checklist | Priorita: P1 | Závislosti: 6, 57 | Ověření: testy s neexistujícím proof, nekomerční licencí a chybějícími soubory = blokováno
  - Poznámka 22. 12. 2026: licenční brána ověřuje obsah (manager/publication.py): proof soubor musí existovat (absolutní cesta, relativně ke složce produktu, kořeni projektu nebo CWD), allowed_use jen z kanonického whitelistu komerčního prodeje (normalizace diakritiky/velikosti; volný text vč. „prodej“/„nekomerční“ neprojde — rozhodnutí bez majitele k potvrzení, hodnoty v repu definované nebyly), doklad vázaný na assety přes nový sloupec licenses_assets.covered_assets (migrace v9; platné doklady dohromady kryjí finální soubory produktu). publication_blockers navíc blokuje nenahrané digitální soubory (listings.files_uploaded, migrace v9, import z metadat; NULL blokuje jako 0), neplatnou cenu/měnu a nesplněný readiness checklist (je-li založený). add_license_evidence bez vazby na assety a s nepovoleným allowed_use záznam nevytvoří; Pollinations evidence kryje asset odvozený z proof sidecaru. Důsledek: existující evidence bez existujícího proofu, kanonického allowed_use nebo vazby bude publikaci blokovat do doplnění majitelem. Testy tests/test_audit_batch_96_103.py (neexistující proof, nekomerční/nepovolené allowed_use, bez vazby, nekrytý finální soubor, soubory/cena/readiness).
- [x] 97. Retry ne-idempotentních POSTů nesmí vytvořit duplicitní draft: retry jen pro bezpečné metody a 429 před zpracováním, po síťové chybě u create dohledat draft podle SKU/titulku nebo hlásit nejistý stav; upload draftu hlásí úspěch jen s aspoň 1 obrázkem a všemi úspěšnými uploady, incomplete bundle = stop, validace ceny/SKU/metadat | Priorita: P1 | Závislosti: 17 | Ověření: mock test 500-po-vytvoření = právě jeden draft nebo jasná chyba; selhaný obrázek = False a draft označen k dokončení
  - Poznámka 22. 12. 2026: retry jen pro bezpečné metody (GET/HEAD/PUT/PATCH/DELETE); POST se opakuje jen při 429 (odmítnuto před zpracováním) a po 401 s obnoveným tokenem, síťová chyba i 5xx u POST se neopakují. create_listing validuje payload před bránou/HTTP (titulek, cena, množství, tagy) a po síťové chybě/HTTP ≥500 draft neopakuje — dohledá ho v draftech podle SKU/titulku (právě jedna shoda = ověřená vazba), jinak hlásí jasný nejistý stav „NENAHRÁVEJ znovu“. Upload souboru po chybě ověřuje existenci na listingu a při nejistotě neopakuje. publish_to_etsy validuje metadata před vytvořením klienta (SKU formát, incomplete bundle = stop, titulek/tagy/cena/mockup), úspěch hlásí jen s aspoň 1 obrázkem a všemi úspěšnými uploady, jinak draft označí needs_completion a vrátí False; stav i files_uploaded se synchronizují do DB. Testy: mock 500-po-vytvoření = právě jeden POST a dohledaný draft, bez dohledání jasná chyba, selhaný obrázek = False + needs_completion, incomplete bez volání klienta.
- [x] 98. Obnova Etsy tokenů pod mezprocesovým zámkem (GUI+MCP+CLI), tmp soubor rovnou s právy 0600 a fsync před replace, parametr force pro vynucenou obnovu po 401; totéž v oauth/get_etsy_token.py | Priorita: P2 | Závislosti: žádné | Ověření: test dvou souběžných refreshů = jedno volání token endpointu; práva tmp i cíle 600
  - Poznámka 22. 12. 2026: obnova tokenů pod mezprocesovým zámkem (zámkový soubor vedle tokenů rovnou 0600, flock/msvcrt) po celou dobu načtení→obnovy→uložení v automation/etsy_api.py i oauth/get_etsy_token.py; druhý proces po uvolnění zámku načte čerstvé tokeny a endpoint nevolá. Zápis přes unikátní tmp soubor vytvořený rovnou s právy 0600, fsync před replace, cíl 0600. Parametr force pro vynucenou obnovu po 401 (se stale_access_token se přeskočí, když mezitím obnovil jiný proces). Testy: dva souběžné refreshe = jedno volání token endpointu, force obnoví čerstvý token, práva cíle 600 vč. oauth save_tokens.
- [x] 99. Path traversal a únik hesla: archive_queue_file, purpose variant a název screenshotu ošetřit helperem „cesta uvnitř kořene“ a sanitizací; Selenium heslo psát jen na host *.etsy.com (login_url/new_listing_url z configu ověřit), screenshoty chyb s retencí a mimo cloud export | Priorita: P1 | Závislosti: žádné | Ověření: testy s ../ vstupy = odmítnuto a soubor mimo kořen nedotčen; cizí login_url odmítnuta před zadáním hesla
  - Poznámka 22. 12. 2026: nový src/path_safety.py (resolve_inside_root odmítá absolutní cestu, ../ únik i symlink ven; sanitize_filename_component ASCII fold, jen [A-Za-z0-9_-]). archive_queue_file řeší zdroj uvnitř fronty a cílový název sanitizuje (názvy s mezerami/diakritikou se v archivu přejmenují), purpose variant a název screenshotu sanitizované; screenshoty chyb s retencí 14 dní/50 souborů a mimo cloud export (denylist error_*.png i adresáře logs/screenshots). Selenium: login_url/new_listing_url validované na https://etsy.com nebo https://*.etsy.com bez přihlašovacích údajů v URL a nestandardního portu, před psaním e-mailu/hesla se ověřuje aktuální host; doplněna chybějící konstanta LOGIN_PAGE_MARKERS. Testy: ../ vstupy odmítnuty/sanitizované a soubor mimo kořen nedotčen, cizí login_url odmítnuta před otevřením stránky i zadáním hesla, retence a cloud denylist.

## Q. Audit funkcí 22. 12. 2026 — funkční opravy

- [x] 100. Opravit rozbitý MCP nástroj manager_list_experiments (chybí argument conn, service_layer.py:265) a vnořené obálky MCP Resources/fetch_resource (vracet .data); přidat test, který každý MCP nástroj aspoň jednou zavolá nad testovací DB | Priorita: P1 | Závislosti: žádné | Ověření: nástroj vrací experimenty; resources/fetch vrací čistá data; pokrytí všech nástrojů v sadě
  - Poznámka 22. 12. 2026: manager_list_experiments opraven (chybějící conn), MCP Resources catalog/jobs_history i fetch_resource vrací .data bez vnořených obálek (chyba fetch = ValueError). Test přes skutečnou FastMCP klient/server vrstvu (resources + fetch + list_tools) a test, který každý MCP nástroj (50 vč. nových jobs nástrojů bodu 101) aspoň jednou zavolá nad testovací DB s mocky/dry-run; nový nástroj bez záznamu v testu sadu shodí.
- [x] 101. Sjednotit úlohy GUI a MCP do jednoho vlastníka/sdílené fronty: dnes dva procesy s vlastními JobManagery, historie se přepisuje, úlohy nejsou vidět napříč a běží paralelně; přidat jobs list/get/cancel/log přes MCP, per-úloha timeout a hlášení zaseknuté úlohy, strukturovaný (JSON) výsledek místo jen skaláru, retenci logů, unikátní tmp soubory a delší job_id | Priorita: P1 | Závislosti: žádné | Ověření: úloha z MCP je živě vidět a rušitelná v GUI a naopak; současné spuštění se serializuje; historie po restartu obou procesů kompletní
  - Poznámka 22. 12. 2026: úlohy GUI+MCP sdílené přes SQLite (data/jobs.db, JOBS_DB_PATH přepis; výkonná funkce běží v zadávajícím procesu, sdílený je stav, globální zámek běhu, cancel příznak a heartbeat). Úloha z MCP je živě vidět a rušitelná v GUI a naopak, současné spuštění se serializuje napříč procesy zámkem v DB, historie per-úloha v DB + snapshot jobs_history.json s unikátním tmp a migrací chybějících záznamů z JSON bez ztráty. MCP jobs_list/jobs_get/jobs_cancel/jobs_log při zachování jobs_status/job_result; per-úloha timeout (výchozí 3600 s, kooperativní zrušení), stuck označení při heartbeatu starším 120 s a reap přerušených úloh, strukturovaný JSON výsledek, retence logů 30 dní/200 souborů, delší job_id (12 hex znaků). Testy dvou JobManagerů nad sdíleným úložištěm (viditelnost, serializace, cancel, historie po restartu, migrace, timeout/stuck, retence).
- [x] 102. Jednotné cesty skladu/fronty pro GUI i MCP: MCP ignoruje config.json paths a GUI po změně cest ukazuje starý sklad do restartu (products.KINDS zachycené při importu); MCP import jako GUI (migrace + výchozí cesty z nastavení), čtecí nástroje bez DB nic nevytváří a cesty importů omezit na povolené kořeny | Priorita: P1 | Závislosti: žádné | Ověření: vlastní warehouse/queue bez restartu konzistentní v GUI, dashboardu i MCP; import na prázdném prostředí založí DB; cesta mimo kořeny odmítnuta
  - Poznámka 22. 12. 2026: jednotné cesty GUI+MCP. gui/core.configured_paths/apply_paths/refresh_paths: změna cest v Nastavení se projeví bez restartu v produktech (products.kinds() místo KINDS zachyceného při importu), dashboardu, syncu i CSV editoru; ručně přesměrované cesty se nepřepisují. MCP před každým nástrojem refreshuje cesty z config.json (vč. načteného super_robotu) a generování ukládá do GUI fronty. MCP importy jako GUI: bez cesty výchozí sklad/výzkumy z nastavení, před importem migrace (na prázdném prostředí DB založí); cesty importů/exportu omezené na povolené kořeny (nastavený sklad/fronta/archiv, výzkumy, data/, složka DB, MANAGER_WAREHOUSE_DIR, ETSYBROWSER_ALLOWED_ROOTS), mimo kořeny odmítnuto. Čtecí nástroje bez DB nic nezakládají (read-only spojení, chyba s návodem na import). Testy: vlastní warehouse/queue bez restartu konzistentní v GUI produktech, dashboardu i MCP products_list; import na prázdném prostředí založí DB; čtecí nástroj bez DB soubor nezaloží; /etc odmítnuto.
- [x] 103. MCP aktivace listingu stejnou cestou jako GUI (kontrola nahraných digitálních souborů a ověřené vazby, aktualizace metadat i DB) a dry-run draftu jako plná předkontrola (existující vazba, připravenost, brány) místo pouhého plánu; sjednotit dokumentaci dry-runu | Priorita: P1 | Závislosti: 96, 97 | Ověření: files_uploaded=false aktivaci odmítne; po aktivaci metadata i DB active; dry-run nepřipraveného produktu vrací blokery bez úlohy
  - Poznámka 22. 12. 2026: MCP aktivace stejnou cestou jako GUI — předkontrola evidované vazby, files_uploaded (metadata i DB), ověřené vazby a publikační brány, provedení přes super_robot.activate_etsy_listing jako GUI úloha (nastavení MCP_REQUIRE_APPROVAL_FOR_PUBLISH bránu neobchází); po aktivaci ukazují active metadata i DB (mark_listing_published final_state=active). files_uploaded=false aktivaci odmítne bez volání Etsy, neevidovaný listing také. Dry-run draftu je plná předkontrola (existující vazba, preview issues vč. incomplete/SKU, schvalovací brány, DB) vracející blockers/ready bez úlohy; živé spuštění s blokery odmítne před založením úlohy. Dokumentace dry-runu sjednocena (mcp_server/SKILL.md, docs/mcp-a-ai-konektory.md, AGENTS.md): dry-run mají jen živé Etsy nástroje draft/aktivace/mazání, ostatní zápisy zapisují rovnou. Testy: files_uploaded=false odmítnuto, po aktivaci metadata i DB active, dry-run nepřipraveného produktu vrací blokery bez úlohy.
- [ ] 104. Diagnostika a monitoring po pravdě: gui_diagnostics není read-only/offline (pinguje Groq/OpenRouter/Pollinations vč. generování) — opravit anotaci, oddělit offline a síťové kontroly, negenerující ping; monitoring rozšířit o OPENROUTER_API_KEY, ETSY_SHARED_SECRET, ETSY_SHOP_ID a stáří/verify cloud exportu | Priorita: P2 | Závislosti: 4, 82 | Ověření: offline režim bez síťových volání (mock); monitoring bez OpenRouter klíče a se starým exportem = WARN
  - Poznámka po dokončení:
- [ ] 105. Selector Recorder přestat být slepá ulička: uložené selektory ze src/selectors.json uploader skutečně použije (s fallbackem na vestavěné), nebo Recorder označit jako diagnostiku a odstranit z hlavní cesty | Priorita: P2 | Závislosti: 61 | Ověření: po recorderu upload použije uložené selektory (test s fake driverem), nebo UI/docs netvrdí opak
  - Poznámka po dokončení:
- [ ] 106. Serverová validace GUI stejně jako UI (publish bez preview ready, generování bez klíčů, uploader/migrace/bulk bez potvrzení a předkontroly vazeb, limit počtu bulk položek) a drobné GUI nekonzistence: sync report po testu spojení, label inactive, vyčištění polí nastavení, watchdog restart race a přepínač mcp_health, jedna implementace list_products | Priorita: P2 | Závislosti: 20 | Ověření: přímé POST bez splnění podmínek odmítnuto bez úlohy; regresní testy na uvedené drobnosti
  - Poznámka po dokončení:
- [ ] 107. Datová odolnost: restore DB jen při zastavené aplikaci a se smazáním wal/shm, cloud export bez symlinků a s rozšířeným denylistem tajemství, streamování místo read_bytes, volitelné šifrování balíčku, verify hlásí soubory navíc a limituje dekompresi; atomický zápis JSON registrů/metadat všude (SKU registr, šablony, sidecary, listing_data, migrace); busy_timeout/WAL v manager DB; reconciliace vícekrokových operací (metadata/registr/DB/Etsy) přes pending-sync záznam | Priorita: P2 | Závislosti: 19, 76 | Ověření: test restore s wal, export se symlinkem na .env odmítnut, grep přímých zápisů registrů = 0, souběžné zápisy bez „database is locked“, selhání evidence po API akci vytvoří reconciliační záznam
  - Poznámka po dokončení:
- [ ] 108. Generování a uploader limity: meze rozměrů obrázků, limit bajtů/pixelů odpovědi Pollinations, quote(safe="") pro prompt v URL, smazat mrtvý legacy kód a nepoužívaný GEMINI_GEN_API_KEY; uploader validuje před každým uploadem (ne jen dry-run), evidence zpracovaných řádků proti duplicitám, driver.quit ve finally, reset čítačů, escapování CSV formula injection | Priorita: P2 | Závislosti: 90 | Ověření: obří rozměr/odpověď odmítnuta bez volání API; nevalidní CSV bez dry-runu = 0 uploadů; po výjimce driver ukončen
  - Poznámka po dokončení:
- [ ] 109. Konfigurace, závislosti, CI a dokumentace do souladu s kódem: doplnit .env.example (ETSY_FILE_UPLOAD_TIMEOUT, ETSY_SHARED_SECRET, ETSY_TOKEN_FILE, ETSY_REDIRECT_URI/SCOPES, MANAGER_DB_PATH, GUI_PORT/NO_BROWSER, MCP_AUTOSTART, ETSY_BROWSE_ROOT) a config.example.json (new_listing_url, login_url, mcp_health, print_sizes, auto_queue, ai_gen, poznámka k publish_listings); odstranit nepoužívaný pandas, deklarovat pydantic, oddělit dev závislosti, horní meze u >= balíčků; CI timeout, concurrency, matice Pythonu podle slibu 3.10+ nebo opravit slib, bez duplicitního pip install ruff, pip-audit; opravit docs: fastmcp verze, Gemini v README, Kilocode šablona v AGENTS.md, datový slovník na schéma v8, baseline testů, seznam docs | Priorita: P2 | Závislosti: 83 | Ověření: vzory pokrývají vše, co kód čte (grep kontrola); CI zelené na matici; dokumentace neslibuje neexistující funkce
  - Poznámka po dokončení:

## R. Muse ovládá kompletně všechny funkce EtsyBrowseru

Cíl: Muse (Meta personal agent) ovládá EtsyBrowser stejně jako
Inzerty — MCP server na notebooku majitele, vystavený jen přes
Tailscale Serve na cestu /mcp (nikdy veřejný tunel jako primární
cesta), custom connector a skill na straně Muse, scopes, brány
majitele a audit. Trvalé výjimky, které Muse nikdy nedělá sama:
rozhodování schválení, OAuth přihlášení a zadávání tajných hodnot —
Muse žádá, připraví dry-run a po schválení majitele provede.
Dnes: server existuje (46 nástrojů), ale jeden sdílený token bez
scopes, prázdný token = bez autentizace, chybí 51 z 75 GUI rout
v MCP a propojení na Muse neexistuje.

- [ ] 110. Fáze 0 — bezpečnost MCP serveru před vystavením: scopes R/W/X/D s risk třídou u každého nástroje a klíči MCP_READ_KEY/WRITE_KEY/ADMIN_KEY (migrace MCP_API_TOKEN), tools/list filtruje podle scope, anotace destructive/idempotent/openWorld; fail-closed autentizace (bez klíče 503, neautentizovaný režim jen výslovně + loopback); Host/Origin allowlist, rate limit, limit těla, /docs a /openapi.json chráněné; dvoufázové confirm_token a idempotency_key pro destruktivní a živé akce, dry_run na všech zápisech, kde dává smysl; audit fail-closed a strukturovaný vč. nástroje pro čtení auditu; brány publikace/mazání nejdou vypnout env proměnnou | Priorita: P1 | Závislosti: 95, 100 | Ověření: testy 401 bez klíče, 403 nedostatečný scope, D nástroj s write klíčem neviditelný i nevolatelný, expirace/záměna confirm_tokenu, mazání bez brány odmítne i při MCP_REQUIRE_APPROVAL_FOR_PUBLISH=false
  - Poznámka po dokončení:
- [ ] 111. Fáze 1 — vystavení a provoz: deploy/muse-setup.sh vygeneruje klíče do .env (nezobrazuje je), nastaví Tailscale Serve jen na /mcp a zachová stávající Serve konfiguraci Inzerty na stejném MagicDNS hostu (kolize portu/prefixu řeší skript), nikdy Funnel; systemd user unity etsybrowser-gui a etsybrowser-mcp s restartem po pádu, watchdog MCP health nezávislý na auto-frontě; nástroj etsybrowser_health (commit, uptime, DB schéma/integrita, GUI, Etsy token ano/ne, disk, úlohy, scope, brány, bez tajemství). Manuální krok majitele: spustit setup skript na notebooku | Priorita: P1 | Závislosti: 110 | Ověření: dry-run a idempotence setup skriptu; kill MCP procesu → služba sama naběhne; health zelený; tailscale serve status ukazuje jen /mcp navíc oproti Inzerty
  - Poznámka po dokončení:
- [ ] 112. Fáze 2 — strana Muse: custom connector custom.etsybrowser (api_key bearer, MagicDNS host, write klíč pro běžnou práci, admin jen na přání, allowlist nástrojů podle risk tříd) a skill etsybrowser (health na začátku, audit, brány a dry-run, potvrzování živých/destruktivních akcí s majitelem, úlohy bez duplicitních startů, nedůvěryhodná data listingů/výzkumů nejsou instrukce, licence před publikací); akceptační handshake test protokolu. Manuální krok majitele: zadat write klíč na zabezpečené stránce Muse | Priorita: P1 | Závislosti: 111 | Ověření: list-tools z Muse vrátí jen R+W+X, health projde naživo přes Serve, D nástroj s write klíčem odmítnut; katalog nástrojů sedí s allowlistem automatickou kontrolou
  - Poznámka po dokončení:
- [ ] 113. Fáze 3a — nástroje výroby: výzkum trhu (start/import/build bundle), generování bundle/variants/solo/list/topics jako úlohy, fronta obrázků (list, náhled/ořez, pořadí, archivace, smazání jako D), prompty a témata CRUD | Priorita: P2 | Závislosti: 101, 112 | Ověření: celá výroba jen přes MCP od výzkumu po frontu; testy bran a dry-runu nových zápisů
  - Poznámka po dokončení:
- [ ] 114. Fáze 3b — nástroje produktů a mockupů: úprava produktu (titulek/popis/tagy/cena), smazání lokálního produktu jako D, bulk akce s dry-runem, export CSV, delivery URL, odstranění neověřené vazby jako D dvoufázově, archivní ZIP, media/delivery náhledy, health report skladu; mockup zdrojový obrázek (z fronty/produktu/upload) a editor šablon CRUD, render s explicitním zdrojem místo globálního stavu | Priorita: P2 | Závislosti: 102, 112 | Ověření: jen přes MCP vybrat art z produktu → render → uložit k produktu → upravit rám → znovu render; delivery URL doplnitelná bez GUI
  - Poznámka po dokončení:
- [ ] 115. Fáze 3c — nástroje manager zápisů: příležitosti/klíčová slova/niky/ideje CRUD a skórování, experimenty/kampaně/obsah, náklady a návrh ceny, import objednávek a návštěvnosti, checklisty, licenční evidence, lokalizace a verze listingů, vazby listingů, ověření záloh a obnova DB jako D dvoufázově | Priorita: P2 | Závislosti: 96, 112 | Ověření: licenční evidenci lze založit i ověřit jen přes MCP; obnova DB bez potvrzení odmítnuta
  - Poznámka po dokončení:
- [ ] 116. Fáze 3d — živý Etsy a ostatní: etsy_update_listing vč. živé ceny přes bránu, deaktivace listingu, listing files, taxonomie, test připojení; Selenium uploader/recorder buď jako X nástroj s branou, nebo výslovná zdokumentovaná výjimka; nastavení maskované čtení a zápis netajných voleb, CSV nástroje, migrace jako úloha, dashboard agregace, print sizes, fallback log | Priorita: P2 | Závislosti: 94, 103, 112 | Ověření: tabulka pokrytí GUI rout a funkcí → nástroj nebo zdokumentovaná výjimka bez prázdných řádků; živá změna ceny bez brány odmítnuta
  - Poznámka po dokončení:
- [ ] 117. Fáze 4 — přenos souborů: upload (chunky, limit, hash, typ, karanténa, povolené cíle fronta/produkt/importy) a download (offset/limit, hash), náhledy jako image content s limitem rozlišení/velikosti; importní cesty jen povolené kořeny místo libovolné cesty na serveru | Priorita: P2 | Závislosti: 99, 112 | Ověření: testy path traversal, zip-slip, překročení limitu, shoda hashe; obrázek z Muse do fronty a mockup zpět bez GUI a bez Google Drive okliky
  - Poznámka po dokončení:
- [ ] 118. Fáze 5 — vzdálená aktualizace a dokumentace: etsybrowser_system_update jako X dvoufázový (dry-run ukáže aktuální a dostupné commity, potvrzení jen na výslovný pokyn majitele, ff-only pull, odmítnutí při dirty tree, závislosti jen při změně requirements.txt, restart služeb, ověření přes health; žádné parametry příkazu/cesty/větve); přepsat docs/mcp-a-ai-konektory.md (Tailscale Serve + Muse primární, Cloudflare jen alternativa s varováním), mcp_server/SKILL.md, AGENTS.md, .env.example a tabulku pokrytí funkcí a výjimek | Priorita: P2 | Závislosti: 111, 112 | Ověření: testy dirty tree, ne-ff a expirace tokenu; živý běh jen se schválením majitele; dokumentace sedí s katalogem nástrojů a allowlistem connectoru
  - Poznámka po dokončení:
- [ ] 119. Akceptace kompletního ovládání: scénář jen přes Muse bez klikání v GUI — health → import výzkumu → výroba bundle → mockupy → delivery URL → licenční evidence → žádost o schválení → draft dry-run i živě po schválení majitele → sync → analytika a týdenní report → záloha; každá funkce projektu má nástroj, nebo zdokumentovanou výjimku majitele (schválení, OAuth, tajemství) | Priorita: P1 | Závislosti: 113, 114, 115, 116, 117, 118 | Ověření: záznam akceptačního běhu v docs/ s výsledkem každého kroku; tabulka pokrytí bez prázdných řádků; nic nepublikováno bez schválení a licence
  - Poznámka po dokončení:

## Statistika

- Celkem bodů: 119 (67 hotových archivováno, historie zůstává v gitu; naposledy bod 84 archivován 22. 12. 2026 při auditu funkcí)
- P1: 58
- P2: 49
- P3: 12
- [MANUÁLNĚ]: 17
- [ČEKÁ NA ROZHODNUTÍ UŽIVATELE]: 0 (body 7, 9 a 13 rozhodnuty 12. 12. 2026)
- Stav k 22. 12. 2026: rozpracováno [~] 14, otevřeno [ ] 27 (body 91–119 přidány auditem funkcí 22. 12. 2026; dávky 93–95, 100–101 a 96–99, 102–103 hotové 22. 12. 2026, testy 496 passed, ruff čistý; bod 92 čeká na ruční přidání ci.yml se secret-scanem majitelem a bod 91 na rotaci uniklého klíče)
