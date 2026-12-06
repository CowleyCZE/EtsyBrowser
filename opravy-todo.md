# EtsyBrowser - TODO List

**Poslední aktualizace:** 30. listopadu 2026
**Pravidlo:** 100% hotové úkoly se při aktualizaci odstraňují (historie zůstává v gitu). Částečně hotové zůstávají s poznámkou.
**Stav ověření:** automatické testy (`python -m pytest tests`) prošly (6. 12. 2026: 180/180 včetně testů líného configu, TEST_ART fallbacku, oddělení mockup logiky od CLI, zachytávání loggingu v GUI úlohách, JSON API /jobs/api a centrální evidence listingů, mazání produktů, výpis tiskových souborů, editor promptů a kontrolní náhled před odesláním, archivace podsložek `Batch_*`, EXIF orientace v SOLO, retry generování obrázků), opraven únik testů do reálného skladu (`_apply_paths` s prázdnou sekcí `paths` už cesty nepřepisuje), GUI startuje a jeho stránky vracejí 200, Chrome se spouští z Pythonu (headless test s example.com), stránka Mockupy byla ručně vyzkoušena. NEOVĚŘENO za běhu s reálnými daty: generování (Groq/Pollinations), publikace přes Etsy API, Selenium upload na Etsy, editor šablon, migrace a veškeré „napsáno“ níže.

---

## P0 - KRITICKÉ (Okamžitá akce)

### Bezpečnost
- [ ] **Zneplatnit uniklý Pollinations klíč `sk_SbG7...`** - ZBÝVÁ NA UŽIVATELI #nová-chyba
  - Klíč byl odstraněn z kódu i z historie gitu, ale musí být zrušen v Pollinations UI (revokace původního tokenu).
- [ ] **Rotace přihlašovacích údajů** - ZBÝVÁ NA UŽIVATELI #nová-chyba
  - Obsah kořenového `.env` (heslo k Etsy účtu, Groq a Pollinations klíč) i `oauth/.env` (shared secret) byl zobrazen v AI konverzaci. Změnit heslo k Etsy a vygenerovat nové API klíče.
  - Smazat složku `_to_delete/` (starý Next.js scaffold a duplicitní `oauth/env`). Ověřit `git status`.

---

## P1 - DŮLEŽITÉ (Vysoká priorita)

### Správnost publikace na Etsy
Pozn.: následující změny jsou napsané, ale NEOTESTOVANÉ proti živému Etsy API.

- [ ] **Ověřit publikaci na reálném draftu** - ČÁSTEČNĚ HOTOVO #nová-chyba
  - Hotovo: `taxonomy_id` z taxonomie (nebo `ETSY_TAXONOMY_ID`), tags jako řetězec, titulek ≤140, max 13 tagů ≤20 znaků, AI disclosure v popisu, ZIPy do `04_Delivery/`, `upload_listing_file`, `update_listing_state`, zveřejnění až po potvrzení, `etsy.listing_id` v `listing_data.json` brání duplicitám. Z GUI jde publikovat z detailu produktu (tlačítka „Nahrát jako draft“ a „Zveřejnit“).
  - Doplněno (6. 12. 2026): ověřeno na živém Etsy — draft 4633694877 vytvořen pro `SP-261123-02-S_melnik` (`publish_draft`), `listing_id` zapsán v `listing_data.json`, state `draft`, žádná publikace. `tags` se posílají jako form-data (řetězec), `taxonomy_id` chyběl v datech produktu a použila se fallback logika. 8/8 obrázků nahráno, 2/3 ZIPy nahrány (`Part2.zip` selhal na write timeout — nový bod níže). Report `docs/cli_report_2026-12-06.md`.
- [x] **Etsy vrací 400 při nahrávání digitálního souboru (PDF s odkazem)** - OPRAVENO retry (ověřit) #nová-chyba
  - Příznaky (24. 11. 04:01, listing 4623552003): `{"error":"An error ocurred while uploading your file, please try again."}`, PDF se nehodilo na draft, obrázky ano. Endpoint pro soubory občas vrací 400 i pro platný požadavek (typicky krátce po vytvoření listingu); kód navíc dělal druhý pokus (ASCII název) jen při diakritice, tedy pro čistě ASCII názvy jen jeden pokus.
  - OPRAVENO v `automation/etsy_api.py`: `upload_listing_file` opakuje pokusy (3× s čekáním 5/20/60 s), při diakritice zkusí i ASCII název, posílá MIME typ podle přípony a po každé chybě ověří, zda soubor na listingu přesto není. Ověřit opakovaným nahráním PDF na draft;
- [x] **Limit Etsy 5 souborů × 20 MB vs. velikost tiskových souborů** - OPRAVENO (viz B-4), ověřit #nová-chyba
  - Bundle (5 artů × 5 velikostí JPEG q95) se do limitu nevejde; `build_delivery_zips` to detekuje a draft nevytvoří. Rozhodnout: PDF s odkazem ke stažení, nižší kvalita/menší sada velikostí pro doručení, nebo jiný způsob doručení.

- [ ] **Write timeout při nahrávání velkého digitálního souboru (`Part2.zip`)** - OPRAVENO (ověřit na živém uploadu) #nová-chyba
  - Příznaky (6. 12. 2026, draft 4633694877): `Part1.zip` i `Part3.zip` prošly, `Part2.zip` selhal 3× na `TimeoutError('The write operation timed out')` i při opakovaném pokusu; ostatní soubory stejné velikosti prošly. `requests` timeout (5, 300) s zahrnuje i odesílání těla požadavku — pomalý upload ~20 MB může 300 s překročit.
  - OPRAVENO v `automation/etsy_api.py`: `FILE_UPLOAD_TIMEOUT` zvýšen na (10, 900) a čtecí/zápisovou složku lze přepsat proměnnou `ETSY_FILE_UPLOAD_TIMEOUT` (sekundy) — čteno při každém pokusu, takže stačí nastavit v `.env` a udělat `core.reload_env()`. Nové testy `tests/test_etsy_file_upload.py`. Ověřit opakovaným nahráním `Part2.zip` na draft (případně nastavit `ETSY_FILE_UPLOAD_TIMEOUT` výš).

- [ ] **Dokončit nebo smazat draft 4633694877 na Etsy** - ZBÝVÁ NA UŽIVATELE #nová-chyba
  - Na draftu z 6. 12. 2026 chybí `Part2.zip` (2/3 digitálních souborů); NEZVEŘEJŇOVAT. V Etsy UI ho ručně dokončete (nahrát chybějící soubor) nebo smažte.

---

## P2 - STŘEDNÍ PRIORITA

### Příprava na GUI (refaktory)
- [x] **Oddělit logiku od příkazové řádky** - DOKONČENO a ověřeno testy (30. 11. 2026) #nová-chyba
  - Hotovo: `run_generation_mode(theme, interactive)`, `run_solo_mode(interactive)` a publikační funkce se dají volat bez `input()`; vrací výsledek a hlásí průběh přes `src/progress.py`. GUI i CLI volají totéž.
  - Doplněno (30. 11. 2026): `automate_folder_processing` vrací `{"processed", "total"}` a nevolá `input()`; vytvoření mockupu je vyjmuto do `create_mockup_for_image(image_path, output_path=None)` (volatelné z GUI i CLI, `browse_and_create_mockup` ho jen používá). Testy `test_automate_folder_processing_returns_counts`, `test_create_mockup_for_image_*` v `tests/test_delivery_and_seo.py`.
- [x] **Odstranit vedlejší efekty při importu** - DOKONČENO a ověřeno testy (1. 12. 2026) #nová-chyba
  - Hotovo: import už nevytváří složky (`ensure_dirs()`), `reload_config()` znovu načte `.env`, ceny, Groq a šablony (GUI ji volá před každou úlohou).
  - Doplněno (1. 12. 2026): `config.json` i `mockup_templates.json` se čtež až při použití (`_ensure_project_config()` / `_ensure_templates()`; `reload_config()` znovu používá `_apply_project_config()`). Import modulu žádný config soubor nečte — ověřeno testem `test_import_super_robot_has_no_config_side_effects` (subprocess). Z .env se při importu stále čte jen `load_dotenv()` (neškodné, hodnoty se obnovují v `reload_config()`). 150/150 testů.
- [x] **Nahradit `print` logováním přes `src/logger.py`** - DOKONČENO a ověřeno testy (1. 12. 2026) #nová-chyba
  - Hotovo: fronta úloh zachytává `print`/stderr z vlákna úlohy do logu úlohy (`logs/jobs/<id>.log`), takže GUI log funguje i s `print`.
  - Doplněno (1. 12. 2026): všechny `print` v `super_robot.py` (207), `etsy_api.py` (36) a `uploader.py` (8) převedeny na `logging` přes nové `src.logger.emit()` s úrovněmi INFO/WARNING/ERROR (dle obsahu zprávy); `CurrentStdoutHandler` píše do aktuálního `sys.stdout`, takžĞ zachytávání GUI úloh i testy (`capsys`) fungují dál — test `test_job_log_captures_logging_emit`. Handlery se nastaví až při prvním logu (import zůstává bez vedlejších efektů); vše jde do jediného rotačního `logs/etsy_uploader.log` (P3 rotace již vyřešena). 151/151 testů.
- [x] **Fronta úloh na pozadí** - HOTOVO a ověřeno (1. 12. 2026): testy jednotek `tests/test_jobs.py` (životní cyklus, průběh, rušení, historie) + GUI smoke testy `tests/test_gui_smoke.py` (úloha spuštěná z GUI přesměřuje na `/jobs/<id>`, stránka Úlohy se vykreslí). Manuální proklik v prohlížeči zůstává volitelný.
  - `src/jobs.py` + `src/progress.py`: běh po jedné úloze, průběh v %, kooperativní zrušení, historie (`data/jobs_history.json`), log na úlohu. Po ověření v GUI bod odstranit.
- [x] **Rozšířit `etsy_api.py` o metody pro GUI** - OPRAVENO (ověřit proti živému API) #nová-chyba
  - Hotovo: `upload_listing_file`, `update_listing_state`, `get_listing`, taxonomie, `get_shop_listings` (stav, limit, offset) a `delete_draft_listing` (30. 11. 2026).

### Chyby a úklid kódu
- [x] **Zpracované obrázky se po SOLO nearchivují** - OPRAVENO (viz S-6) a ověřeno testy (30. 11. 2026: `test_solo_uses_topic_for_seo_and_archives_source`, `test_solo_failure_keeps_source_and_removes_product`, `test_archive_queue_file_flattens_subfolders`; 147/147 testů) #nová-chyba
  - `run_solo_mode` nechává zdrojové obrázky v `_To_Edit`; druhé spuštění vytvoří duplicitní produkty. `archive_old_files` navíc přesouvá jen soubory v kořeni `_To_Edit`, ne podsložky `Batch_*`. Po úspěšném zpracování zdroj přesunout do `03_Archive/`.
- [x] **`run_list_mode` duplikuje sestavení bundlu** - OPRAVENO a ověřeno statickou kontrolou kódu (30. 11. 2026): obě cesty volají `build_bundle(client, trend, prompts, progress)` #nová-chyba
  - Kroky (SKU, složky, obrázky, tiskové soubory, mockupy, SEO, metadata) jsou zkopírované z `run_generation_mode`. Vytáhnout do jedné funkce `build_bundle(theme, style, prompts)`.
- [x] **Sjednotit konfiguraci promptů: prompts.json vs prompts2.json vs promptsvzor.json** #nová-chyba
  - Určit jednu aktivní verzi, zbytek přesunout do `data/archive/`; dvě README (`README.md`, `README_auto_etsy.md`) sloučit.
- [x] **`fill_csv.py` mapování je nevyužité a nekonzistentní** #nová-chyba
  - `ETSY_FIELDS` mapuje `shop_section -> shop_section_id`, ale `generate_etsy_csv` vypisuje sloupec `shop_section`. Mapování se nikde nepoužívá. Sloučit a uklidit.
- [x] **Závislosti: zastaralé pinování a kompletnost** #nová-chyba
  - `requirements.txt` pinuje `groq==0.4.2`; zkontrolovat, že obsahuje vše, co kód importuje, a jak se liší od `oauth/requirements.txt`. V `uploader.py` zůstal nepoužitý import `generate_etsy_csv`. Pro testy GUI přibyly `pytest` a `httpx`.
- [x] **`automate_folder_processing` vypisuje předstíraný průběh menu** - OPRAVENO (ověřit) #nová-chyba
  - Funkce už netiskne falešné „AUTOMATICKá volba“ a volby menu; vypisuje skutečný průběh (kolik složek zpracováno, zdrojový obrázek, přeskakování prázdných složek).
  - Funkce tiskne texty, jako by uživatel zadával volby ("AUTOMATICKá volba"). Zjednodušit na skutečný průběh se smysluplným logem.
- [x] **Singles mají generický titulek a tagy** - OPRAVENO (viz S-5) a ověřeno testy (30. 11. 2026: `test_solo_uses_topic_for_seo_and_archives_source`, `test_solo_without_groq_falls_back_to_generic_seo`; 147/147 testů) #nová-chyba
  - `run_solo_mode` vždy používá "wall art, printable, digital download". Generovat SEO přes LLM i pro singly (po vyřešení bodu o titulcích v P1).

---

## P2 - GUI: FUNKCE (cíl: ovládat z jednoho místa vše, co aplikace umí)

Poznámka: GUI poběží lokálně na tvém počítači (`127.0.0.1`), klíče a hesla se do prohlížeče nikdy neposílají. Selenium upload otevírá reálné okno Chrome; 2FA/captchu musí uživatel vyřešit ručně.

Poznámka: vše níže označené „napsáno“ je NEOTESTOVANÉ. Nejdřív spustit (`bash start.sh`) a ověřit, zejména tlačítko „Připojit k Etsy“, uložení nastavení, běh jedné úlohy a náhled mockupu. Pak body odstranit.

- [x] **GUI-0: Kostra aplikace** - OVĚŘENO (1. 12. 2026): všechny stránky vrací 200 (`tests/test_gui_smoke.py::test_pages_render`), GUI uživatel spouštěl. Sekce „Rychlý start – GUI“ doplněna do `README.md` (bash start.sh / python -m gui, port 8080 přes `GUI_PORT`).
- [x] **GUI-1: Dashboard** - NAPSÁNO, neotestováno. Obsahuje poslední úlohy; chybí rychlá tlačítka.
  - Doplněno (1. 12. 2026): rychlá tlačítka na dashboardu (Generovat, Uploader, Mockupy, Sklad, Nastavení) vedle karet. 154/154 testů.
- [x] **GUI-2: Připojení k Etsy** - NAPSÁNO, neotestováno. Opraveno: tlačítko dřív nenašlo `ETSY_API_KEY` uložený v kořenovém `.env` (OAuth skript čte jen `oauth/.env`).
  - Doplněno (6. 12. 2026): ověřeno na živém Etsy — token se automaticky obnovil, `python automation/etsy_api.py` vypsalo „Spojení úspěšné! Obchod: StorkVisionArt“, `tasks.etsy_data_available()` = True (report `docs/cli_report_2026-12-06.md`). `http://127.0.0.1:8080/etsy` vrátilo 404, protože na portu 8080 na uživatelově stroji běžela jiná služba (není chyba GUI; `/etsy` vrací 200 v `tests/test_gui_smoke.py`).
- [x] **GUI-3: Nastavení** - NAPSÁNO, neotestováno. Chybí nastavení cest ke složkám (závisí na refaktoru `Config`).
  - Doplněno (6. 12. 2026): sekce „Cesty ke složkám“ v Nastavení — `input_queue`, `warehouse`, `archive` (čtení z `config.json` → sekce `paths`, relativní cesty vůči kořeni projektu, prázdné pole = výchozí cesta). Cesty se přebindují v GUI (`core.apply_paths`, při startu GUI i po uložení) i v automatizaci (`super_robot._apply_paths` volané z `reload_config`), takž úlohy zůstávají konzistentní; Singles/Bundles a `_To_Edit` se odvozují automaticky. Dále opraven popisek „Ceny (USD)“ → „Ceny (EUR)“ v `settings.html`. Test `test_settings_paths_save_and_apply` (165/165).
- [x] **GUI-4: Sklad produktů** - NAPSÁNO, neotestováno: seznam s náhledy, hledání, filtr stavu, úprava titulku, popisu, tagů a ceny. Chybí smazání a zobrazení tiskových souborů.
  - Doplněno (1. 12. 2026): smazání produktu z disku (`POST /products/{kind}/{folder}/delete`, `shutil.rmtree` s povinným potvrzením zaškrtnutím, listing na Etsy zůstává — upozornění v UI) a karta „Tiskové soubory (04_Delivery)“ v detailu produktu (název, velikost, stažení přes nové `/delivery/{kind}/{folder}/{filename}` s ochranou proti cestě mimo produkt). Testy `test_product_shows_delivery_files_and_download`, `test_product_delete_requires_confirm_and_removes_dir`. 156/156 testů.
- [x] **GUI-5: Generování Bundle (automatické)** - NAPSÁNO, neotestováno (stránka Generovat: vlastní téma nebo průzkum trhu, průběh, log, zrušení). Doplněno (6. 12. 2026): ověřeno testy — stránka Generovat a import průzkumu (`test_generate_page_shows_prompt_for_any_ai`, `test_import_preview_and_build_from_research`, `test_build_from_research_requires_keys`) a celá pipeline bez sítě (`fake_pipeline`, `test_run_generation_mode_with_complete_research_needs_no_groq`). 179/179 testů. Zbývá ruční proklik v prohlížeči.
- [x] **GUI-6: Generování ze seznamu a editor promptů** - ČÁSTEČNĚ: spuštění `data/prompts.json` z GUI je napsáno; chybí formulářový editor promptů.
  - Doplněno (1. 12. 2026): editor promptů `/generate/prompts` (odkaz „Upravit prompty“ na stránce Generovat) — načte `data/prompts.json`, validuje JSON (chyby se zobrazí, soubor se nepřepíše), ukládá atomicky přes `.tmp`; umí vytvořit soubor i když neexistuje. Test `test_prompts_editor_load_save_and_validation`. 157/157 testů.
- [x] **GUI-7: SOLO zpracování** - NAPSÁNO, neotestováno: nahrání obrázků do fronty (výběr souborů), zpracování, archivace. Chybí přetažení myší a náhledy.
  - Doplněno (6. 12. 2026): přetažení myší (dropzone na `/generate`, přidá soubory do výběru, zvýraznění při tažení) a miniatury ve frontě (nový endpoint `/generate/queue/thumbnail`, 72 px, ochrana proti cestě mimo `_To_Edit`, EXIF orientace). Test `test_queue_thumbnails_and_dropzone` (163/163). Manuální proklik v prohlížeči zůstává na uživateli.
- [ ] **GUI-8: Mockupy** - OVĚŘENO uživatelem v prohlížeči (`gui/mockups.py`, stránka Mockupy): nahrání obrázku (nebo `TEST_ART_PATH` jako testovací obrázek), výběr šablony s miniaturami a stavem konfigurace, náhled vykreslený stejnou funkcí `render_mockup` jako při generování, stažení v plné velikosti. Zbývá: výběr obrázku z fronty nebo ze skladu produktů, uložení mockupu přímo k produktu. Test `test_mockup_preview_and_download` prošel (28/28 testů OK, GUI nastartovalo a `/` vrátilo 200); ruční zkouška proběhla bez chyby.
- [ ] **GUI-9: Editor šablon (kalibrace rohů)** - NAPSÁNO, neotestováno v prohlížeči (`/mockups/editor`): klikání 4 rohů (perspektiva) nebo 2 rohů (obdélník), přetahování bodů, výběr/založení kategorie, uložení do `mockup_templates.json`, smazání konfigurace. Validace pořadí rohů a hranic je v `gui/mockups.py` s testem `test_template_editor_saves_validates_and_removes` (nespuštěn). Zbývá: odstranit `data/mereni.html` a `run_config_server` v `super_robot.py` po ověření editoru.
  - Doplněno (6. 12. 2026): `test_template_editor_saves_validates_and_removes` prošel (159/159). Zbývá ruční ověření v prohlížeči a poté úklid (`data/mereni.html`, `run_config_server`).
- [x] **GUI-10: Publikace na Etsy přes API** - ČÁSTEČNĚ: tlačítka „Nahrát jako draft“ a „Zveřejnit“ (s potvrzením poplatku) v detailu produktu, běží jako úlohy. Chybí kontrolní náhled před odesláním a zobrazení stavu přímo z Etsy.
  - Doplněno (1. 12. 2026): kontrolní náhled před odesláním v detailu produktu (karta „Kontrolní náhled před odesláním“) — ukazuje titulek, cenu, počet tagů/mockupů/digitálních souborů, přítomnost odkazu ke stažení a seznam kontrol připravenosti (titulek, tagy, cena ≥ 0.20, mockupy, odkaz u bundlu, digitální soubory u single); připravenost potvrdí zprávou „Vypadá to v pořádku“. Zobrazení stavu přímo z Etsy zůstává neověřené (vyžaduje běh s reálným API). Test `test_product_publish_preview_shows_issues_and_ready`. 158/158 testů.
- [ ] **GUI-11: Selenium dávkový upload a CSV** - NAPSÁNO, neotestováno (`/uploader`, `gui/csvtools.py`): editor `products.csv` (přidání, mazání, validace titulku/ceny/tagů, upozornění na chybějící obrázky, nezobrazené sloupce se zachovají), spuštění uploaderu jako úlohu (viditelné okno / headless, průběh po produktech, zrušení zavře prohlížeč, shrnutí v Úlohy). Při 2FA/captche ve viditelném okně uploader počká až 5 minut na ruční dokončení. Test `test_uploader_csv_editor_and_run` nespuštěn; skutečný upload na Etsy zatím nedoběhl: první pokus ze GUI selžel při startu Chrome (`Exec format error` u chromedriveru z webdriver-manageru), opraveno v `src/browser_utils.py` (Selenium Manager + oprava cesty), ověřit znovu. Login a start Chrome fungují. Chyba „Uh oh! page not found“: uploader otevíral neexistující `/listings/new`; opraveno na `/your/shops/<obchod>/tools/listings/create` (přepsatelné `new_listing_url` v `config.json`), neověřeno. Další krok: selektory formuláře jsou nalezeny (`selectors_found.json`, `selectors_report.md`) a zapracovány do nového `upload_single_product` (fotky, kategorie `inline-category-6844`, texty, štítky, radia, AI disclosure, digitální soubory ze sloupce `digital_files` v CSV, výchozí je uložení konceptu, `publish_listings: true` v `config.json` publikuje); OTESTOVÁNO 23. 11.: přihlášení, fotky, kategorie Digital Prints + typ Digital, texty, štítky, radia, uložení konceptu probehlo (1/1). Zbývá: ověřit koncept na Etsy, případně přepsat `src/selectors.json` (soubor je stále prázdný) a import ze skladu vyzkoušet na reálných produktech.
  - Doplněno (2. 12. 2026): sloupec `digital_files` v CSV editoru (včetně upozornění na chybějící soubory na disku), import produktů ze skladu do CSV (tlačítko „Doplnit produkty ze skladu“ na `/uploader`, párování podle titulku, obrázky z 02_Marketing_Assets, digitální soubory z 04_Delivery), ovládání Selector Recorderu z GUI (automatická detekce jako úloha, výstup do `src/selectors.json`; interaktivní režim zůstává v terminálu), smazány `_upload_single_product_legacy` a `_login_legacy` včetně mrtvých helperů (`get_selector`, `find_element`, `upload_image`, `set_digital_product`, `add_tags`, `_wait_for_manual_verification`). Testy `test_uploader_warehouse_import_and_recorder` a rozšířený `test_uploader_csv_editor_and_run`. 159/159 testů.
  - Doplněno (6. 12. 2026): oba testy znovu prošly (159/159, offline). Zbývá ověření na reálném Etsy (koncept) a vyplnění `src/selectors.json`.
- [x] **GUI-12: Archivace a migrace** - NAPSÁNO, neotestováno: archivace fronty je tlačítko na stránce Generovat; migrace starých produktů (`/migrate`, `automation/migrate_products.py`) s náhledem plánu (dry-run), potvrzením a během jako úloha. Migrace přiděluje SKU z perzistentního čítače (dřív vzniklo každé spuštění od 01), zapisuje do `automation/02_Warehouse`, původní složky nemění a evidence hotových je v `data/migrated_products.json`. CLI: `python automation/migrate_products.py --source CESTA [--apply]`. Testy `tests/test_migrate.py` a `test_migrate_page_and_run` nespuštěny (kód a testy prošly jen statickou kontrolou, bez nalezených chyb). Doplněno (6. 12. 2026): testy `tests/test_migrate.py` běží v sadě (plán, dry-run, apply + paměť) a nový `test_migrate_page_and_run` (stránka /migrate, potvrzení, spuštění jako úloha se zástupnou funkcí). 179/179 testů. Zbývá ruční proklik migrace na reálných starých produktech.
  - Doplněno (6. 12. 2026): testy `tests/test_migrate.py` a `tests/test_gui_smoke.py::test_migrate_page_and_run` prošly (159/159, offline). Zbývá ruční proklik v GUI.
- [x] **GUI-13: Logy a historie úloh** - ČÁSTEČNĚ HOTOVO: stránka Úlohy, detail s průběhem a logem, zrušení, stažení logu. Chybí filtr chyb a živé obnovování bez reloadu stránky.
  - Doplněno (1. 12. 2026): nový JSON endpoint `/jobs/api` + živé obnovování stránky Úlohy JS dotazem každé 2 s (bez reloadu, `<meta refresh>` se po prvním dotazu odstraní); filtry Vše/Běžící/Hotové/Chyby; hodnoty se do HTML escapují. Test `test_jobs_api_returns_items`. 154/154 testů.
- [ ] **GUI-14: Postupné nasazení** - doporučené pořadí: (1) kostra + dashboard + připojení k Etsy + nastavení, (2) sklad produktů + publikace, (3) generování a SOLO, (4) mockupy a editor šablon, (5) uploader, archivace, logy

---

## P3 - NÍZKÁ PRIORITA

- [ ] **Sjednotit jazyk kódové báze** - mix CZ/EN v log zprávách, docstringách a README. Zvolit jednu konvenci (např. CZ pro logy a UI, EN pro docstrings).
- [x] **logger.py: nový log soubor na každý běh** - OPRAVENO (ověřit): `TimedRotatingFileHandler` (rotace o půlnoci, backupCount 14), jediný `logs/etsy_uploader.log`.
- [x] **`TEST_ART_PATH` v `super_robot.py`** - OPRAVENO a ověřeno testy (30. 11. 2026): Windows cesta už není default; `ensure_test_art()` použije `TEST_ART_PATH` z `.env` (GUI: Nastavení), jinak vygeneruje placeholder `images/test_art.png` (1536×2048). `run_mockup_test_mode` vytvoří obrázek automaticky. Testy `test_ensure_test_art_*` v `tests/test_delivery_and_seo.py`. `migrate_products.py` už má parametr `--source` a rozumný default.
- [x] **dry-run mód pro uploader** (`--dry-run`) - OPRAVENO (ověřit): `EtsyUploader.validate_products` (titulek ≤140, cena, max 13 tagů ≤20 znaků, existence obrázků) + `run_bulk_upload(csv, dry_run)` vrací seznam problémů bez spuštění prohlížeče; CLI `python -m src.uploader --dry-run`.
- [ ] **User-agent (OPRAVENO v `src/browser_utils.py`, neověřeno spuštěním; po reálném uploadu bod odstranit) nesedí s versí prohlížeče** - UA se sestavuje ze skutečné hlavní verze Chrome (`build_user_agent`). Dodatečně opraveno: `selenium_stealth.stealth()` bez parametru `user_agent` UA znovu přepisoval původním (Linux) UA, takže předchozí přepis nepůsobil; nyní se UA předává i do `stealth()`. Ověřit: `driver.execute_script('return navigator.userAgent')` musí vrátit Chrome/<skutečná verze> s Windows NT a `navigator.platform` = Win32.

---

## P4 - DLOUHODOBÉ

- [ ] **Přejít ze Selenium na oficiální Etsy API v3 všude** - `automation/etsy_api.py` umí draft, obrázky a automatickou obnovu tokenu. Selenium upload podléhá banům a změnám Etsy UI; udržovat jen jako fallback.
- [x] **Testy a CI** - DOKONČENO a plně ověřeno (30. 11. 2026): 140/140 testů prošlo, CI workflow (ruff + pytest) proběhlo v pořádku na GitHub Actions. Doplněny `tests/test_token_refresh.py` (mock HTTP: uložení nových tokenů, čerstvý token, obnova jiným procesem, chybějící refresh token, HTTP i síťová chyba) a `tests/test_fill_csv.py` (read/generate/validate + `generate_sku`: formát, pořadí, perzistence registru). CI workflow `.github/workflows/ci.yml` (ruff + pytest) na push/PR.
  - Následná oprava (30. 11. 2026): test odhalil, že `refresh_access_token` volal API i pro čerstvý token (podmínka pohlídala jen změnu refresh tokenu jiným procesem); opraveno — čerstvý token v souboru = bez operace.
- [ ] **Vyplnit src/selectors.json reálnými selektory** - šablona je prázdná (všechny `primary: ""`), takže Selenium běží jen na `DEFAULT_SELECTORS`. Spustit Selector Recorder a commitnout výsledek.
- [x] **Persistní evidence nasazených listingů** - SQLite/JSON log SKU -> listing_id, aby opakované běhy neduplikovaly produkty (základ pro stav ve skladu v GUI-4).
  - Doplněno (1. 12. 2026): JSON evidence `data/listing_registry.json` (SKU -> listing_id, stav, čas) atomicky zapisovaná z `_record_listing_state()`, volaného vždy z `_save_etsy_state()` (draft i aktivace); cesta se řeší až při zápisu, takže respektuje přesměrované adresáře v testech. Testy `test_save_etsy_state_records_central_registry`, `test_record_listing_state_ignores_missing_sku_or_id`. 154/154 testů.
- [x] **Jednoduché spuštění pro nováčka** - DOKONČENO (1. 12. 2026): `start.sh` (auto-venv + závislosti + GUI) i `python -m gui` jsou popsány v `README.md` v sekci „Rychlý start – GUI“ včetně adres a stránek GUI.

---

## STATISTIKA

- P0 (Kritické): 2
- P1 (Důležité): 2
- P2 (Střední): 9 (příprava a úklid) + 15 (GUI) = 24
- P3 (Nízké): 3
- P4 (Dlouhodobé): 4
- **Celkem otevřeno: 34**

---

## REVIZE 23. 11. 2026: „Nový Bundle (5 obrazů)“ a „Vlastní obrázky (SOLO → Single produkty)“

Zkontrolováno čtením kódu (`gui/tasks.py`, `automation/super_robot.py`, `gui/templates/generate.html`). Nic z toho nebylo spuštěno; opravy označené níže jako opravené je nutné ověřit (`python -m pytest tests` a ruční běh).

### Opravené chyby (ověřit)
- [x] **B-1 Bundle nejde vygenerovat: `TypeError: Client.__init__() got an unexpected keyword argument 'proxies'`** (historie úloh 22. 11. 23:11). Příčina: `groq==0.4.2` je nekompatibilní s `httpx>=0.28`. OPRAVENO v `requirements.txt` (`groq>=0.18`), **je nutné spustit `pip install -U -r requirements.txt` ve `.venv`** a znovu vyzkoušet. Týká se i Generování ze seznamu (SEO texty).
  - Doplněno (6. 12. 2026): `pip install -U -r requirements.txt` v `.venv` proběhlo, `groq` 1.7.0 (>= 0.18); testy prošly. Report `docs/cli_report_2026-12-06.md`. Opakování generování bundlu na živém běhu zůstává v bodě „Co ověřit po opravách“.
- [x] **B-2 Selhání se tvářilo jako „hotovo“.** `generate_bundle` vracel `False` a SOLO nevracelo nic, úloha tedy skončila jako úspěšná i bez jediného produktu. OPRAVENO v `gui/tasks.py` a `run_solo_mode` (vrací počet ok/failed, při 0 úspěších vyhodí chybu; výsledek úlohy ukazuje „Vytvořeno X, selhalo Y“). Ověřit, že `tests/test_gui_smoke.py` s tím počítá.
  - Doplněno (6. 12. 2026): ověřeno testy — `gui/tasks.py` (řádky 79–80) vrací „Vytvořeno X produktů, selhalo Y“ a při 0 úspěšných volá RuntimeError; `tests/test_delivery_and_seo.py` pokrývá `run_solo_mode` pro {"ok": 1, "failed": 0} i {"ok": 0, "failed": 1}. 159/159 testů.
- [x] **S-1 „Archivovat frontu“ nearchivovala podsložky `Batch_*`.** Fronta v GUI je ukazuje (`queue_files` používá `rglob`), ale `archive_old_files` brala jen soubory v kořeni, takže obrázky z generování ze seznamu zůstávaly a po dalším „Zpracovat“ vznikaly duplicitní produkty. OPRAVENO: prochází podsložky, používá `shutil.move` (`os.rename` selhává mezi disky) a maže prázdné `Batch_*`. Doplněno (6. 12. 2026): testy `test_archive_old_files_moves_batch_subfolders` (přesune `Batch_7/*` do archivu, smaže prázdnou `Batch_*`, vyčistí topics.json, další běh SOLO už nic nezdvojí) a `test_archive_queue_file_flattens_subfolders`. 173/173 testů.
- [x] **S-2 Diakritika v názvu souboru zničila název produktu.** `Mělník.png` → `Mlnk` (písmena s diakritikou zmizela úplně) a titulek „MontSaintMichel Wall Art…“ byl bez mezer. OPRAVENO: `_ascii_slug` (Mělník → Melnik) pro složky a `_title_from_filename` (rozdělí na slova). Stejně se čistí téma bundlu; složka je omezena na 40 znaků. Doplněno (6. 12. 2026): ověřeno testy `test_solo_uses_topic_for_seo_and_archives_source` a `test_solo_without_groq_falls_back_to_generic_seo` (soubor `Melnik.png` → složka/titulek `Melnik`, `_ascii_slug` + `_title_from_filename`). 173/173 testů.
- [x] **S-3 Rozpracovaný produkt zůstal ve skladu při chybě.** OPRAVENO: složka se při chybě smaže (SKU se přesto spotřebuje, aby zůstalo unikátní). Doplněno (6. 12. 2026): test `test_solo_failure_keeps_source_and_removes_product` (zdroj zůstane ve frontě, nehotová složka produktu se smaže). 173/173 testů.
- [x] **S-4 Fotky z telefonu byly otočené** (EXIF orientace se ignorovala). OPRAVENO: `ImageOps.exif_transpose`. Přidáno také varování při rozlišení pod 1500 px na kratší straně. Doplněno (6. 12. 2026): nový test `test_solo_respects_exif_orientation` (JPEG 2000×1000 s EXIF orientací 6 → tisk i `00_Master_Source.png` mají 1000×2000). 173/173 testů.
- [x] **B-3 Bundle s jiným počtem promptů než 5.** LLM občas vrátí jiný počet nebo jiný typ položek, bundle by měl méně obrazů s titulkem „Set of 5“. OPRAVENO: `get_prompts` vždy vrací přesně 5 (chybějící doplní variantami). `market_research` navíc ověřuje klíče odpovědi, jinak použije záložní téma. Doplněno (6. 12. 2026): test `test_get_prompts_respects_count` (LLM vrátí jen 2 prompty → doplněno na 5, resp. 6) a `test_build_bundle_follows_research_price_count_seo_and_skips_groq` (bundle podle `recommended_image_count`). 173/173 testů.

### Neopravené chyby a rizika (potřebují rozhodnutí)
- [x] **B-4 (P0) Bundle se nedá nahrát na Etsy přes API.** OPRAVENO, varianta A (ověřit): bundle se doručuje jako jediné PDF s klikacím odkazem (`write_link_pdf`, `build_external_delivery`). Na stránce produktu: „Připravit ZIP ke stažení“ (`prepare_download_archive` → `04_Delivery/<SKU>_Full_Print_Files.zip`), pole „Odkaz ke stažení“ (ukládá se do `listing_data.json` → `delivery.download_url`). Bez odkazu se draft bundlu nevytvoří. Nahrání ZIPu na Drive/Dropbox zůstává ruční. Původní popis: Jeden single dává 5 tiskových souborů a 3 ZIPy (~55 MB). Bundle má 5 obrazů × 5 velikostí = 25 souborů, tedy zhruba 15 ZIPů, ale Etsy dovoluje max. 5 souborů po 20 MB. `build_delivery_zips` to správně zablokuje a nahrávání skončí chybou. Návrhy: (a) tiskové soubory bundlu dát na externí úložiště a do ZIPu uložit jen PDF s odkazem, (b) snížit kvalitu JPEG (95 → 85) a velikosti pro bundle, (c) rozdělit bundle na dva až tři listingy. Doporučeno (a). Odhad velikosti vychází z logu singlu, skutečné velikosti ověřit. Doplněno (6. 12. 2026): kód ověřen testy `test_link_pdf_is_wellformed`, `test_link_pdf_rejects_bad_url`, `test_external_delivery_needs_url_and_creates_pdf`, `test_prepare_download_archive_zips_everything`, `test_bundle_download_url_is_validated_and_saved` (180/180). Zbývá ověřit nahrání draftu bundlu na živém Etsyu (uživatel).
- [x] **B-5 (P1) Tisky ořezávané ze čtverce.** OPRAVENO, varianta A (ověřit): Pollinations generuje 3:4 (1536×2048), tiskové sady podle orientace zdroje (`print_sizes_for`, čtvercové 12×12/16×16/20×20 pro čtvercový zdroj), prompty žádají okraje kolem motivu. Původní popis: Pollinations generuje 1024×1024 a tisk se ořezává na střed na 16:9, 20:11, 24:13 (~44 % výšky se ztratí) a na 15:20, 16:20 (~25 % šířky). Motiv se může useknout. Návrh: generovat v poměru 3:4 a přidat čtvercové velikosti (např. 12×12, 16×16), případně motiv dogenerovat (outpainting), nebo v GUI dát náhled ořezů. Doplněno (6. 12. 2026): kód ověřen testy `test_print_sizes_follow_source_orientation_and_mockup_sets` (sada podle orientace, čtvercové pro 1:1) a `test_crop_loss_fraction_and_warnings` (varování >30 %, viz S-7); prompty žádají 3:4 s okraji (viz `_get_prompts_raw`). 180/180 testů. Zbývá ověřit na živém generování (uživatel).
- [x] **B-6 (P1) Zvětšení z 1024 px na 7200 px (7×).** OPRAVENO, varianta A (ověřit): výchozí rozlišení 1536×2048 (`config.json` → `image.width/height` přepíše), zvětšení je tedy zhruba 3×. Nutné ověřit, že plán Pollinations 2048 px zvládne (při chybě 4xx zkus nižší hodnotu v `config.json`). Původní popis: Výsledek je měkký i s UnsharpMask. Návrh: vyšší výchozí rozlišení z Pollinations (např. 2048) nebo AI upscaler (Real-ESRGAN) před tiskem; upozornění v popisu produktu na reálné rozlišení. Doplněno (6. 12. 2026): kód ověřen testy `tests/test_upscaler.py` (AI upscale + fallback) a `test_ensure_test_art_generates_placeholder` (výchozí 1536×2048); rozlišení lze přepsat `config.json` → `image.width/height`. 180/180 testů. Zbývá ověřit plán Pollinations na živém generování (uživatel).
- [x] **B-7 (P1) Mockupy bundlu ukazují vždy jen jeden obraz.** OPRAVENO, varianta A (ověřit): `01_Main_Thumbnail` je přehledová koláž všech obrazů (`create_bundle_overview`), ostatní mockupy používají obrazy cyklicky a šablony bez opakování (`make_mockups`). Původní popis: `random.choice(images)` pro každý z 8 mockupů, přitom soubory se jmenují „02_Bundle_Overview“ a „07_Size_Comparison“. Návrh: přehledový mockup/koláž všech 5 obrazů (hlavní prodejní obrázek bundlu). Doplněno (6. 12. 2026): kód ověřen testy `test_build_bundle_names_art_continuously_and_flags_incomplete`, `test_bundle_overview_is_created`, `test_make_mockups_first_is_overview_with_fallback`, `test_make_mockups_cycles_images_and_reports_failures` a `test_print_sizes_follow_source_orientation_and_mockup_sets` (přehledová koláž + cyklické obrazy, 8 unikátních mockupů pro single). 180/180 testů. Zbývá ověřit vizuálně na živém produktu (uživatel).
- [x] **B-8 (P2) Pollinations bez opakování.** OPRAVENO (ověřit): 3 pokusy se zpožděním 0/8/20 s; bundle s méně obrazy se označí `incomplete` + varování v GUI, názvy `Art_A…` jsou souvislé. Původní popis: `generate_image` při chybě 429/5xx nebo timeoutu hned vrací `None` a obraz se přeskočí, bundle pak může mít méně obrazů a mezery v názvech (`Art_A`, `Art_C`). Návrh: 3 pokusy s rostoucím zpožděním a při neúspěchu celý bundle označit jako neúplný. Doplněno (6. 12. 2026): nové testy `test_generate_image_retries_then_succeeds` (2× 429 → 3. pokus uspěje) a `test_generate_image_client_error_does_not_retry` (401 = jediný pokus). 173/173 testů.
- [x] **B-9 (P2) `create_mockup` selže potichu.** OPRAVENO (ověřit): `create_mockup` hlásí kategorii bez šablon, použije náhradní, `make_mockups` vrací počet selhání, ty se zapíšou do `warnings` v `listing_data.json` a zobrazí na stránce produktu. Původní popis: Když kategorie šablon neexistuje (názvy jsou česky s diakritikou, např. „Obyčejný byt“) nebo chybí soubor šablony, mockup nevznikne a nikdo o tom neví; Etsy pak dostane méně než 8 obrázků. Návrh: vracet výsledek, hlásit varování a použít náhradní kategorii. Šablonu také vybírat bez opakování, ať se 8 obrázků neopakuje. Doplněno (6. 12. 2026): testy `test_make_mockups_cycles_images_and_reports_failures`, `test_create_mockup_for_image_returns_none_on_failure`, `test_create_mockup_for_image_handles_bad_file` (počet selhání → `warnings` v `listing_data.json`). 173/173 testů.
- [x] **B-10 (P2) Fallback SEO pro bundle** má jen 3 obecné tagy a prázdný popis. Návrh: při selhání Groq zopakovat dotaz, doplnit tagy z tématu a produkt označit jako „neúplné SEO“ (blokovat publikaci).
  - Doplněno (6. 12. 2026): SEO dotaz se při selhání Groq zopakuje (`SEO_ATTEMPTS = 2` v `generate_seo_text`), fallback tagy se odvozují z tématu a klíčových slov (`_fallback_tags`, obecné tagy jen jako doplnění) a nekompletní SEO se zapíše jako `seo_generated: false` + varování v `listing_data.json`. Kontrolní náhled před publikací v GUI neúplné SEO blokuje (nová kontrola v `gui/products.py`). Testy `test_bundle_fallback_seo_uses_theme_and_flags_incomplete`, `test_generate_seo_text_retries_on_error`, `test_publish_preview_blocks_incomplete_seo` (168/168).
- [x] **S-5 (P1) SOLO nemá žádné SEO.** OPRAVENO, varianta A (ověřit): pole „téma / klíčová slova“ u každého obrázku ve frontě (`automation/00_Input_Queue/topics.json`), Groq z něj + názvu souboru vytvoří titulek, popis a 13 tagů (`generate_solo_seo`); bez Groq klíče nebo při chybě se použijí obecné texty a produkt má `seo_generated: false` (upozornění v detailu). Původní popis: Titulek je jen název souboru + „Wall Art - Digital Download Printable“, tagy jsou 3 obecné a popis prázdný (přes API se použije jen „Digital printable wall art. Instant download.“). Návrh: pole „téma/klíčová slova“ pro každý obrázek v GUI a generování titulku, popisu a 13 tagů přes Groq (případně vision modelem z náhledu obrázku). Doplněno (6. 12. 2026): kód ověřen testy `test_solo_uses_topic_for_seo_and_archives_source` (Groq z tématu + názvu souboru, 13 tagů) a `test_solo_without_groq_falls_back_to_generic_seo` (fallback + `seo_generated: false`). 180/180 testů. Zbývá ověřit na živém běhu (uživatel).
- [x] **S-6 (P1) Zpracované obrázky zůstávají ve frontě** OPRAVENO, varianta A (ověřit): po úspěšném zpracování se zdroj přesune do `03_Archive/RRRR_MM` (`archive_queue_file`), při chybě zůstává ve frontě; `archive_old_files` používá stejnou funkci. Původní popis: a při dalším „Zpracovat frontu“ se zpracují znovu (nový SKU, duplicitní produkt). GUI to jen popisuje v textu. Návrh: po úspěšném zpracování obrázek automaticky přesunout do `03_Archive/RRRR_MM` (nebo si pamatovat zpracované soubory podle hashe) a v GUI ukazovat stav u každého souboru. Doplněno (6. 12. 2026): kód ověřen testy `test_solo_uses_topic_for_seo_and_archives_source` (zdroj po úspěchu v archivu, téma spotřebováno), `test_solo_failure_keeps_source_and_removes_product` (při chybě zůstává) a `test_archive_old_files_moves_batch_subfolders`. 180/180 testů. Zbývá ověřit na živém běhu (uživatel).
- [ ] **S-7 (P2) Poměr stran se neřeší.** Portrétní zdroj se ořezává na široké formáty a naopak. Návrh: náhled ořezů v GUI, výběr vyráběných velikostí a varování, když by se ořezalo víc než 30 % obrazu. ČÁSTEČNĚ HOTOVO (6. 12. 2026): varování při ořezu >30 % obrazu implementováno — `crop_loss_fraction`/`crop_warnings_for` v `super_robot.py`, `process_high_quality_print` ho vrací a zapisuje do `warnings` v `listing_data.json` (SOLO i bundle), fronta v GUI ho ukazuje (endpoint `/generate/queue/crops`). Testy: `test_crop_loss_fraction_and_warnings`, `test_process_high_quality_print_reports_crop_warnings`, `test_solo_stores_crop_warnings_in_listing_data`, `test_queue_crop_warnings_endpoint` (177/177). ZBÝVÁ: grafický náhled ořezů (obrázky) a výběr vyráběných velikostí v GUI.
- [x] **S-8 (P2) Průběh jen po souborech.** Jeden single trvá desítky sekund (5 velikostí + 8 mockupů). Návrh: průběh po krocích (tisky, mockupy, metadata) a volitelně vícevláknové zpracování.
  - Doplněno (6. 12. 2026): SOLO hlásí průběh po krocích uvnitř souboru — tiskové soubory (15 %), mockupy (50 %), metadata a SEO (85 % slotu souboru); bundl už krokový průběh měl. Test `test_solo_reports_step_progress` (169/169). Vícevláknové zpracování záměrně neřešeno (volitelné, riziko duplicit SKU a API limitů) — při zájmu nový bod.
- [x] **S-9 (P2) Nahrávání souborů v GUI.** `save_upload` kontroluje typ a limit 80 MB, ale ověření obrázku proběhne až po uložení a bez náhledu. Návrh: miniatury ve frontě, mazání jednotlivých souborů z fronty, nahrávání přetažením (navazuje na GUI-7).
  - Doplněno (6. 12. 2026): všechny tři části hotovy — miniatury a přetažení v GUI-7, mazání jednotlivých souborů z fronty tlačítkem „Odebrat“ (POST `/generate/queue/delete`, potvrzení dialogem, smaže soubor, jeho téma z `topics.json` i prázdnou složku `Batch_*`, ochrana proti cestě mimo `_To_Edit`). Test `test_queue_delete_removes_file_topic_and_empty_batch_dir` (164/164).
- [x] **X-1 (P2) Měna.** OPRAVENO (ověřit): metadata, migrace, uložení produktu v GUI i popisek ceny používají EUR. Původní popis: `create_listing_data` zapisuje `"currency": "USD"`, ale obchod počítá v EUR (Etsy ukazuje „EUR 3.99“). Cena se přes API posílá v měně obchodu, takže 5,90 / 9,90 jsou eura. Sjednotit popisek a ceny v `config.json`.
  - Doplněno (6. 12. 2026): ověřeno v kódu — `create_listing_data` zapisuje EUR, migrace i GUI počítají v EUR; opraven zůstávající popisek „Ceny (USD)“ v `gui/templates/settings.html`. Testy 165/165.
- [x] **X-2 (P3) `TEST_ART_PATH`** má v `super_robot.py` výchozí Windows cestu (`c:\Users\cowle\...`), na Linuxu nefunguje. Nastavit v `.env` nebo použít obrázek ze složky `images/`.
  - Doplněno (6. 12. 2026): ověřeno v kódu — výchozí hodnota je `images/test_art.png` (bez Windows cesty), při absenci se placeholder dogeneruje (`ensure_test_art`). Testy `test_ensure_test_art_generates_placeholder` a `test_ensure_test_art_prefers_existing_env_path`.

### Co ověřit po opravách
1. `pip install -U -r requirements.txt`, pak `python -m pytest tests`.
2. V GUI → Generovat: „Nový Bundle“ s vlastním tématem (úloha nesmí skončit chybou `proxies`, vznikne 5 obrazů).
3. Nahrát obrázek s diakritikou v názvu (např. `Mělník.png`) → složka `SP-…-S_Melnik`, titulek „Melnik Wall Art - …“.
4. „Archivovat frontu“ po generování ze seznamu (podsložky `Batch_*` musí zmizet z fronty).
5. `python -m pytest tests` včetně nového `tests/test_delivery_and_seo.py` (doručení přes odkaz, mockupy, bundle, SOLO SEO a archivace).
6. Bundle: Generovat → Sklad produktů → detail: „Připravit ZIP“, nahrát na Drive/Dropbox, vložit odkaz, „Nahrát jako draft“. Na Etsy má být jedno PDF s klikacím odkazem a 8 obrázků, první je koláž.
7. SOLO: nahrát obrázek, vyplnit téma, „Zpracovat frontu“: titulek/popis/13 tagů odpovídají tématu a obrázek zmizí z fronty (je v `automation/03_Archive/`).

---

## REVIZE 23. 11. 2026 (2): Průzkum trhu a „Nový Bundle“ podle průzkumu

Kód zkontrolován čtením (`automation/market_research.py`, `automation/super_robot.py`, `gui/tasks.py`, `gui/app.py`, `gui/templates/generate.html`, `tests/test_market_research.py`, `tests/test_bundle_from_research.py`). Nic z toho nebylo spuštěno.

- [x] **R-1 Automatický průzkum se skutečnými daty z Etsy** - NAPSÁNO, neověřeno proti živému API. `market_research.discover`: změří kandidátní niky na reálných inzerátech (`listings/active`: počet konkurentů, ceny, velikosti sad z titulků, oblíbení, tagy) a vybere nejlepší. Bez `ETSY_API_KEY` je výsledek výslovně označen jako odhad AI (`data_source = llm_estimate`). Ověřit: v GUI → Generovat → „Jen průzkum“ s nastaveným `ETSY_API_KEY` (a `ETSY_SHARED_SECRET` v `oauth/.env`). Doplněno (6. 12. 2026): kód ověřen testy `tests/test_market_research.py` (`test_discover_with_real_data_picks_best_niche_and_recommends_from_market`, fallback na seed niky i odhad bez klíče; 180/180). Zbývá ověření proti živému Etsy API (uživatel).
  - *Ověřeno testy (23. 11. 2026):* `tests/test_market_research.py` ověřil `analyze_listings`, `recommend_from_stats`, mockovaného Etsy klienta (odesílání klíče, retry, chybné klíče), discovery s reálnými daty i fallback při absenci/chybě klíče (`data_source = llm_estimate`).
- [x] **R-2 Bundle podle průzkumu** - NAPSÁNO, neověřeno: `build_bundle` použije `recommended_image_count`, `recommended_price` (EUR), prompty, SEO a klíčová slova z průzkumu; Groq dogeneruje jen to, co chybí; průzkum se uloží do `03_Metadata/market_research.json` a `listing_data.json → research`. Doplněno (6. 12. 2026): kód ověřen testy `tests/test_bundle_from_research.py` (počet obrazů, cena EUR, prompty, SEO a klíčová slova z průzkumu; 180/180). Zbývá živý běh (uživatel).
  - *Ověřeno testy (23. 11. 2026):* `tests/test_bundle_from_research.py` ověřil předání počtu obrazů (2–12), cenotvorby, SEO a promptů z průzkumu do `build_bundle`, uložení metadat (`market_research.json` a `listing_data.json`), generování přehledové koláže pro různé počty obrázků i běh bez Groq API při kompletním průzkumu.
- [x] **R-3 Prompt pro libovolnou AI + import JSON** - NAPSÁNO, neověřeno: stránka Generovat obsahuje prompt (kopírování, stažení `.txt`, volitelné téma), pole pro vložení odpovědi AI, validaci s českými chybami, náhled průzkumu a tlačítko „Vytvořit bundle podle tohoto průzkumu“. Import toleruje ```json bloky, obalení do `research`/`result`, čísla typu `8,90 €` a cizí měny (převod na EUR). Doplněno (6. 12. 2026): kód ověřen testy `test_ai_prompt_contains_schema_theme_and_roundtrips_through_import` a `test_import_preview_and_build_from_research` (180/180). Zbývá ruční proklik v prohlížeči (uživatel).
  - *Ověřeno testy (23. 11. 2026):* `tests/test_market_research.py` a `tests/test_bundle_from_research.py` ověřily generování AI promptu (`build_ai_prompt`), parsing volného textu / markdown bloků, normalizaci, převody měn a čísel s čárkou, validaci a integraci do GUI (`/generate` endpoint, formulář importu a náhled).
- [x] **R-4 Volitelný AI upscale (Real-ESRGAN)** - NAPSÁNO, neověřeno živým během pipeline: integrace `realesrgan-ncnn-vulkan` do `process_high_quality_print` v `super_robot.py`. Konfigurace v `config.json` (`image.upscaler`, `image.upscaler_model`, `image.upscaler_path`). Výchozí hodnota `none` (stávající Lanczos + DETAIL). Při chybě binárky, chybě GPU nebo timeoutu bezpečný návrat na stávající metodu. Jednotkové testy v `tests/test_upscaler.py` otestovaly úspěch, chybějící binárku, selhání i timeout. Doplněno (6. 12. 2026): kód ověřen testy `tests/test_upscaler.py` (úspěch, chybějící binárka, selhání, timeout → fallback, zrušení, subprocess; 180/180). Zbývá ověření živým během s reálnou binárkou (uživatel).
- [x] Detekce `ETSY_API_KEY` v GUI počítá i s `oauth/.env` (`tasks.etsy_data_available`), dřív se klíč uložený jen tam tvářil jako chybějící.
- [x] `config.example.json`: sekce `image` a `research` (min/max cena, počet testovaných nik, kurzy); `data/research/` v `.gitignore`.
- Ověřit: `python -m pytest tests` (hlavně `test_market_research.py`, `test_bundle_from_research.py`, `test_gui_smoke.py`), potom ruční běh: Generovat → „Jen průzkum“ → import JSON z AI → „Vytvořit bundle podle tohoto průzkumu“ (počet obrazů, cena a SEO v detailu produktu musí odpovídat průzkumu).

---

## POKYNY PRO AI

1. **Priorita:** P0 > P1 > P2 > P3 > P4
2. **Odškrtávání:** Změňte `- [ ]` na `- [x]` pro hotové úkoly
3. **Úklid:** Dokončené úkoly při aktualizaci dokumentu odstraňte (historie zůstává v gitu)
4. **Přidávání:** Nové úkoly přidejte na konec příslušné sekce s `#nová-chyba`
5. **Formát:** Udržujte stejný formát pro konzistenci
6. **Postup:** Před pokračováním ověřte, že naposledy označený bod skutečně funguje (spuštění/test), teprve pak pokračujte dalším bodem

---

## 🚀 Nová vylepšení

Návrhy produktového designéra a seniorního vývojáře (11. 12. 2026). Pořadí = doporučená priorita (nejvýše = největší přínos proti vynaložené práci).

- [ ] **V-1: Živý auto-refresh úloh a notifikace dokončení**
  - Přínos: Uživatel nemusí ručně obnovovat stránku (F5), když běží generování bundlu (řádově minuty) nebo zpracování fronty. Dashboard, `/jobs` i detail úlohy se samy aktualizují a při dokončení se zobrazí oznámení (toast / notifikace prohlížeče), i když je uživatel na jiné stránce GUI.
  - Princip: Endpoint `/jobs/api` už existuje — malý JS (`setInterval` + `fetch`) v `base.html`, který při běžící úloze polluje JSON a překresluje progress bar + stav; při přechodu do `done`/`failed` flash zpráva nebo Notification API. Žádná změna backendu.
- [ ] **V-2: Automatické zpracování fronty (watchdog složky `_To_Edit`)**
  - Přínos: Uživatel jen přetáhne obrázky do fronty a aplikace je sama zpracuje na Single produkty — bez klikání na „Zpracovat frontu". Zrychlí rutinní práci na minimum.
  - Princip: Opt-in přepínač v Nastavení + dlouhotrvající „watchdog" zadání do `src/jobs.py`, které každou ~30 s zkontroluje frontu a při nových souborech zavolá stávající `run_solo_mode(interactive=False)`; v GUI ukazatel, že auto-mód běží.
- [ ] **V-3: Hromadné akce ve skladu produktů (bulk)**
  - Přínos: „Připravit ZIP" a „Nahrát jako draft" dnes jdou jen u jednoho produktu. Zaškrtnutím více produktů se dávka zpracuje jako jedna úloha na pozadí — příprava 10 bundlů na publikaci je jedno kliknutí.
  - Princip: Checkboxes v `products.html` + nový endpoint `POST /products/bulk`, který projde vybrané produkty a zavolá stávající `prepare_archive_zip` / `publish_draft` v jedné úloze `src/jobs.py` s per-produktem progress a souhrnem chyb.
- [ ] **V-4: Synchronizace stavů listingů z Etsy**
  - Přínos: Lokální stav („nový / draft na Etsy / publikováno") se může rozejít s realitou při ručních úpravách na Etsy. Tlačítko „Synchronizovat s Etsy" zpřesní stavy všech produktů s `listing_id` a odhalí i ručně smazané/deaktivované listingy.
  - Princip: Nová funkce v `automation/etsy_api.py` postavená na existujícím `get_shop_listings`/`get_listing` (stav, title, cena), aktualizace `listing_data.json` (atomický zápis) a přehledová tabulka rozdílů v GUI.
- [ ] **V-5: Zdravotní přehled („Co je potřeba dokončit")**
  - Přínos: Varování se dnes schovávají uvnitř jednotlivých produktů (`seo_generated: false`, `warnings` u ořezů/mockupů, `files_uploaded: false`). Jedna stránka ukáže všechny nekompletní produkty najednou — vidí se, co před publikací opravit, bez proklikávání skladu.
  - Princip: Při výpisu produktů (`core.list_products`) číst `listing_data.json` (už se načítá kvůli titulku) a agregovat `warnings` + příznaky; nová stránka `/health` nebo filtr ve skladu („jen s varováními").
- [ ] **V-6: Odhad nákladů a času před spuštěním generování**
  - Přínos: Před spuštěním bundlu uživatel uvidí, kolik obrázků/tiskových souborů/SEO dotazů se vygeneruje a orientací jak dlouho to potrvá (a kolik kredity Pollinations/Groq zhruba spotřebují) — méně překvapení, lepší rozhodnutí „jen průzkum" vs. celý bundle.
  - Princip: Čistá výpočetní funkce (počet obrazů × 5 tisků × 8 mockupů × SEO volání z `config.json`), zobrazená v názvu tlačítka nebo pod ním na `generate.html`; rozšíření stávajícího textu „Spotřebuje kredity" na konkrétní čísla.
- [ ] **V-7: Stránka Diagnostika (jedno kliknutí = „je vše připraveno?")**
  - Přínos: Špatný klíč, vypršený token nebo chybějící binárka upscaleru se dnes projeví až uprostřed generování (ztracené minuty i kredity). Diagnostika hned na začátku ověří Groq klíč, dostupnost Pollinations, platnost Etsy tokenu, existenci upscaleru a volné místo na disku.
  - Princip: Nová stránka `/diagnostics` s lehkými kontrolami (hlavičky, ping endpointů s krátkým timeoutem, `Path.exists()`, `shutil.disk_usage`) ve stylu stávajícího „Testovat spojení" na `/etsy`; výsledky jako seznam ✓/✗ s tipem, co doplnit v Nastavení.
- [ ] **V-8: Editace zbývajícího configu v GUI (obrázky, upscaler, pravidla průzkumu)**
  - Přínos: Velikost generovaného obrázku, upscaler a limity průzkumu trhu (min/max cena, počet testovaných nik, kurzy) se dají dnes měnit jen ruční editací `config.json`. V Nastavení je uživatel přepne bez restartu (config se načítá líně přes `reload_config()`).
  - Princip: Rozšířit `apply_settings`/`settings_view` v `gui/core.py` o sekce `image.*` a `research.*` (validace čísel přes stávající `_num`), nová pole do `settings.html`; žádné změny v automatizaci.
- [ ] **V-9: Export přehledu produktů do CSV**
  - Přínos: Jedním kliknutím stáhne tabulku všech produktů (SKU, titulek, cena, stav, tagy, listing_id) — pro daňové/obchodní přehledy, kontrolu tagů i hledání duplicit mimo aplikaci.
  - Princip: Endpoint `/products/export.csv`, který projde stejná data jako `core.list_products` a vrátí CSV (`utf-8`, `newline=""` dle projektových zvyklostí); tlačítko ve skladu.
- [ ] **V-10: „Vytvořit podobný produkt" z detailu produktu**
  - Přínos: Když se produktu daří, jedním klikem se spustí nový bundle se stejným tématem/stylem (téma, klíčová slova a styl se předvyplní z `listing_data.json`/`research` původního produktu) — zrychlí rozšiřování úspěšných nik.
  - Princip: Tlačítko v `product.html` → odkaz na `/generate?theme=…` (předvyplněný formulář) nebo přímé volání `generate_bundle(theme)`; téma se vytáhne z uloženého `research.bundle_theme` nebo titulku.
- [ ] **V-11: Řazení a výběr ve frontě SOLO (zpracovat jen vybrané, změnit pořadí)**
  - Přínos: Fronta se dnes zpracovává celá v pevném pořadí. Uživatel si vybere, které obrázky zpracovat teď (např. jen ty s vyplněným tématem) a v jakém pořadí — užitečné pro „jistě úspěšné" kusy nebo šetření kreditů.
  - Princip: Checkboxes + tlačítka „nahoru/dolů" v `queue-item` (pořadí uložit do `topics.json` nebo vedlejšího JSON ve frontě); endpoint `/generate/solo` už přijímá explicitní seznam `file_N`, takže jde jen o filtrování seznamu v GUI.
