# EtsyBrowser - TODO List

**Poslední aktualizace:** 30. listopadu 2026
**Pravidlo:** 100% hotové úkoly se při aktualizaci odstraňují (historie zůstává v gitu). Částečně hotové zůstávají s poznámkou.
**Stav ověření:** automatické testy (`python -m pytest tests`) prošly (1. 12. 2026: 178/178 včetně testů líného configu, TEST_ART fallbacku, oddělení mockup logiky od CLI, zachytávání loggingu v GUI úlohách, JSON API /jobs/api a centrální evidence listingů, mazání produktů, výpis tiskových souborů, editor promptů, kontrolní náhled před odesláním, editoru šablon a uploaderu/CSV; nově i fallback SEO bundlu B-10 a blokace neúplného SEO v náhledu publikace), GUI startuje a jeho stránky vracejí 200, Chrome se spouští z Pythonu (headless test s example.com), stránka Mockupy byla ručně vyzkoušena. NEOVĚŘENO za běhu s reálnými daty: generování (Groq/Pollinations), publikace přes Etsy API, Selenium upload na Etsy, editor šablon, migrace a veškeré „napsáno“ níže.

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
  - Zbývá: spustit na jednom produktu, ověřit formát `tags` (řetězec vs. pole) a nalezené `taxonomy_id`, případně opravit.
- [x] **Etsy vrací 400 při nahrávání digitálního souboru (PDF s odkazem)** - OPRAVENO retry (ověřit) #nová-chyba
  - Příznaky (24. 11. 04:01, listing 4623552003): `{"error":"An error ocurred while uploading your file, please try again."}`, PDF se nehodilo na draft, obrázky ano. Endpoint pro soubory občas vrací 400 i pro platný požadavek (typicky krátce po vytvoření listingu); kód navíc dělal druhý pokus (ASCII název) jen při diakritice, tedy pro čistě ASCII názvy jen jeden pokus.
  - OPRAVENO v `automation/etsy_api.py`: `upload_listing_file` opakuje pokusy (3× s čekáním 5/20/60 s), při diakritice zkusí i ASCII název, posílá MIME typ podle přípony a po každé chybě ověří, zda soubor na listingu přesto není. Ověřit opakovaným nahráním PDF na draft;
- [x] **Limit Etsy 5 souborů × 20 MB vs. velikost tiskových souborů** - OPRAVENO (viz B-4), ověřit #nová-chyba
  - Bundle (5 artů × 5 velikostí JPEG q95) se do limitu nevejde; `build_delivery_zips` to detekuje a draft nevytvoří. Rozhodnout: PDF s odkazem ke stažení, nižší kvalita/menší sada velikostí pro doručení, nebo jiný způsob doručení.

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
- [ ] **GUI-2: Připojení k Etsy** - ČÁSTEČNĚ OVĚŘENO testy (1. 12. 2026): `test_etsy_data_available_reads_all_env_sources` (kořenový `.env`, `oauth/.env` i proměnná prostředí), `test_etsy_page_renders_and_test_connection` (stránka `/etsy` a test připojení s mockem). Opraveno: tlačítko dřív nenašlo `ETSY_API_KEY` uložený v kořenovém `.env` (OAuth skript čte jen `oauth/.env`). Zbývá: ruční proklik OAuth v prohlížeči s reálnými klíči.
- [ ] **GUI-3: Nastavení** - DOPLNĚNO (1. 12. 2026): nastavení cest ke složkám (`config.json` → `paths`: input_queue, warehouse, archive; relativní cesty k projektu) — karta „Složky“ na `/settings`, aplikuje se hned na sklad/frontu v GUI i na pipeline před další úlohou (`sr.apply_paths` v `_apply_project_config`); cesty mimo projekt se odmítnou. Testy `test_settings_paths_saved_and_applied`, `test_settings_rejects_path_outside_project`. Zbývá: ruční proklik v prohlížeči.
- [x] **GUI-4: Sklad produktů** - NAPSÁNO, neotestováno: seznam s náhledy, hledání, filtr stavu, úprava titulku, popisu, tagů a ceny. Chybí smazání a zobrazení tiskových souborů.
  - Doplněno (1. 12. 2026): smazání produktu z disku (`POST /products/{kind}/{folder}/delete`, `shutil.rmtree` s povinným potvrzením zaškrtnutím, listing na Etsy zůstává — upozornění v UI) a karta „Tiskové soubory (04_Delivery)“ v detailu produktu (název, velikost, stažení přes nové `/delivery/{kind}/{folder}/{filename}` s ochranou proti cestě mimo produkt). Testy `test_product_shows_delivery_files_and_download`, `test_product_delete_requires_confirm_and_removes_dir`. 156/156 testů.
- [ ] **GUI-5: Generování Bundle (automatické)** - ČÁSTEČNĚ OVĚŘENO testy (1. 12. 2026): běh úlohy z formuláře vlastního tématu (`/generate/bundle`) — chybějící klíče blokují, úloha se spustí a stránka Úlohy zobrazí výsledek (`test_generate_bundle_task_flow`); průzkum trhu a bundle z průzkumu má testy v `tests/test_bundle_from_research.py`. Zbývá: živý běh s reálnými klíči (Pollinations/Groq).
- [x] **GUI-6: Generování ze seznamu a editor promptů** - ČÁSTEČNĚ: spuštění `data/prompts.json` z GUI je napsáno; chybí formulářový editor promptů.
  - Doplněno (1. 12. 2026): editor promptů `/generate/prompts` (odkaz „Upravit prompty“ na stránce Generovat) — načte `data/prompts.json`, validuje JSON (chyby se zobrazí, soubor se nepřepíše), ukládá atomicky přes `.tmp`; umí vytvořit soubor i když neexistuje. Test `test_prompts_editor_load_save_and_validation`. 157/157 testů.
- [ ] **GUI-7: SOLO zpracování** - ČÁSTEČNĚ OVĚŘENO testy (1. 12. 2026): běh úlohy „Zpracovat frontu“ (`/generate/solo`) s tématy, prázdná fronta se odmítne, stránka Úlohy zobrazí „Vytvořeno X, selhalo Y“; nově i Odebrat soubor z fronty (`/generate/queue/delete`, uklidí prázdnou složku Batch_* a téma; `test_solo_queue_task_flow_and_delete`). Nahrání souborů: `test_upload_accepts_images_and_rejects_other_files`. Doplněno (1. 12. 2026): miniatury ve frontě a nahrávání přetažením (drag & drop). Zbývá: ruční proklik v prohlížeči.
- [ ] **GUI-8: Mockupy** - OVĚŘENO uživatelem v prohlížeči (`gui/mockups.py`, stránka Mockupy): nahrání obrázku (nebo `TEST_ART_PATH`), výběr šablony s miniaturami, náhled přes `render_mockup`, stažení v plné velikosti. Doplněno (1. 12. 2026): výběr obrázku z fronty (`/mockups/art/queue`) i ze skladu produktů (`/mockups/art/product`) a uložení mockupu přímo k produktu (`/mockups/save-to-product` → `02_Marketing_Assets/99_Mockup_*.jpg`, nepřepisuje existující). Test `test_mockup_art_from_queue_and_save_to_product`. Doplněno (1. 12. 2026): nahrávání přetažením (drag & drop, sdílený skript v `base.html`). Zbývá: ruční proklik v prohlížeči. Test `test_mockup_preview_and_download` prošel (28/28 testů OK, GUI nastartovalo a `/` vrátilo 200); ruční zkouška proběhla bez chyby.
- [ ] **GUI-9: Editor šablon (kalibrace rohů)** - NAPSÁNO, neotestováno v prohlížeči (`/mockups/editor`): klikání 4 rohů (perspektiva) nebo 2 rohů (obdélník), přetahování bodů, výběr/založení kategorie, uložení do `mockup_templates.json`, smazání konfigurace. Validace pořadí rohů a hranic je v `gui/mockups.py` s testem `test_template_editor_saves_validates_and_removes` (prošel, 1. 12. 2026). Odstraněno (1. 12. 2026): `data/mereni.html` a `run_config_server` v `super_robot.py` (menu volba 6) — jediný editor šablon je nyní `/mockups/editor`. Zbývá: ruční proklik editoru v prohlížeči.
- [x] **GUI-10: Publikace na Etsy přes API** - ČÁSTEČNĚ: tlačítka „Nahrát jako draft“ a „Zveřejnit“ (s potvrzením poplatku) v detailu produktu, běží jako úlohy. Chybí kontrolní náhled před odesláním a zobrazení stavu přímo z Etsy.
  - Doplněno (1. 12. 2026): kontrolní náhled před odesláním v detailu produktu (karta „Kontrolní náhled před odesláním“) — ukazuje titulek, cenu, počet tagů/mockupů/digitálních souborů, přítomnost odkazu ke stažení a seznam kontrol připravenosti (titulek, tagy, cena ≥ 0.20, mockupy, odkaz u bundlu, digitální soubory u single); připravenost potvrdí zprávou „Vypadá to v pořádku“. Zobrazení stavu přímo z Etsy zůstává neověřené (vyžaduje běh s reálným API). Test `test_product_publish_preview_shows_issues_and_ready`. 158/158 testů.
- [ ] **GUI-11: Selenium dávkový upload a CSV** - NAPSÁNO, neotestováno (`/uploader`, `gui/csvtools.py`): editor `products.csv` (přidání, mazání, validace titulku/ceny/tagů, upozornění na chybějící obrázky, nezobrazené sloupce se zachovají), spuštění uploaderu jako úlohu (viditelné okno / headless, průběh po produktech, zrušení zavře prohlížeč, shrnutí v Úlohy). Při 2FA/captche ve viditelném okně uploader počká až 5 minut na ruční dokončení. Test `test_uploader_csv_editor_and_run` prošel (1. 12. 2026, 162/162); smazány nepoužívané `_upload_single_product_legacy`, `_login_legacy`, `_choose_category_legacy` a jejich pomocníci (`upload_image`, `set_digital_product`, `add_tags`) v `src/uploader.py`. Sloupec `digital_files` už je v `products.csv`. Skutečný upload na Etsy zatím nedoběhl: první pokus ze GUI selžel při startu Chrome (`Exec format error` u chromedriveru z webdriver-manageru), opraveno v `src/browser_utils.py` (Selenium Manager + oprava cesty), ověřit znovu. Login a start Chrome fungují. Chyba „Uh oh! page not found“: uploader otevíral neexistující `/listings/new`; opraveno na `/your/shops/<obchod>/tools/listings/create` (přepsatelné `new_listing_url` v `config.json`), neověřeno. Další krok: selektory formuláře jsou nalezeny (`selectors_found.json`, `selectors_report.md`) a zapracovány do nového `upload_single_product` (fotky, kategorie `inline-category-6844`, texty, štítky, radia, AI disclosure, digitální soubory ze sloupce `digital_files` v CSV, výchozí je uložení konceptu, `publish_listings: true` v `config.json` publikuje); OTESTOVÁNO 23. 11.: přihlášení, fotky, kategorie Digital Prints + typ Digital, texty, štítky, radia, uložení konceptu probehlo (1/1). Zbývá: ověřit koncept na Etsy, upload digitálních souborů (sloupec `digital_files` v CSV je připraven, zatím netestován), případně přepsat `src/selectors.json` (soubor je stále prázdný). Doplněno (1. 12. 2026): generování CSV ze skladu produktů — tlačítko „Vygenerovat ze skladu produktů“ na `/uploader` (`POST /uploader/csv/generate`, `csvtools.generate_from_warehouse`); přeskakuje produkty už nahrané na Etsy, zachová extra sloupce (`digital_files`). Test `test_csv_generated_from_warehouse`. Zbývá: ovládání Selector Recorderu z GUI.
- [ ] **GUI-12: Archivace a migrace** - NAPSÁNO, neotestováno: archivace fronty je tlačítko na stránce Generovat; migrace starých produktů (`/migrate`, `automation/migrate_products.py`) s náhledem plánu (dry-run), potvrzením a během jako úloha. Migrace přiděluje SKU z perzistentního čítače (dřív vzniklo každé spuštění od 01), zapisuje do `automation/02_Warehouse`, původní složky nemění a evidence hotových je v `data/migrated_products.json`. CLI: `python automation/migrate_products.py --source CESTA [--apply]`. Testy `tests/test_migrate.py` a `test_migrate_page_and_run` prošly (1. 12. 2026, 162/162).
- [x] **GUI-13: Logy a historie úloh** - ČÁSTEČNĚ HOTOVO: stránka Úlohy, detail s průběhem a logem, zrušení, stažení logu. Chybí filtr chyb a živé obnovování bez reloadu stránky.
  - Doplněno (1. 12. 2026): nový JSON endpoint `/jobs/api` + živé obnovování stránky Úlohy JS dotazem každé 2 s (bez reloadu, `<meta refresh>` se po prvním dotazu odstraní); filtry Vše/Běžící/Hotové/Chyby; hodnoty se do HTML escapují. Test `test_jobs_api_returns_items`. 154/154 testů.
- [ ] **GUI-14: Postupné nasazení** - doporučené pořadí: (1) kostra + dashboard + připojení k Etsy + nastavení, (2) sklad produktů + publikace, (3) generování a SOLO, (4) mockupy a editor šablon, (5) uploader, archivace, logy

---

## P3 - NÍZKÁ PRIORITA

- [ ] **Sjednotit jazyk kódové báze** - mix CZ/EN v log zprávách, docstringách a README. Zvolit jednu konvenci (např. CZ pro logy a UI, EN pro docstrings).
- [x] **logger.py: nový log soubor na každý běh** - OPRAVENO (ověřit): `TimedRotatingFileHandler` (rotace o půlnoci, backupCount 14), jediný `logs/etsy_uploader.log`.
- [x] **`TEST_ART_PATH` v `super_robot.py`** - OPRAVENO a ověřeno testy (30. 11. 2026): Windows cesta už není default; `ensure_test_art()` použije `TEST_ART_PATH` z `.env` (GUI: Nastavení), jinak vygeneruje placeholder `images/test_art.png` (1536×2048). `run_mockup_test_mode` vytvoří obrázek automaticky. Testy `test_ensure_test_art_*` v `tests/test_delivery_and_seo.py`. `migrate_products.py` už má parametr `--source` a rozumný default.
- [x] **dry-run mód pro uploader** (`--dry-run`) - OPRAVENO (ověřit): `EtsyUploader.validate_products` (titulek ≤140, cena, max 13 tagů ≤20 znaků, existence obrázků) + `run_bulk_upload(csv, dry_run)` vrací seznam problémů bez spuštění prohlížeče; CLI `python -m src.uploader --dry-run`.
- [ ] **User-agent (OPRAVENO v `src/browser_utils.py`, neověřeno spuštěním; po reálném uploadu bod odstranit) nesedí s versí prohlížeče** - UA se sestavuje ze skutečné hlavní verze Chrome (`build_user_agent`). Dodatečně opraveno: `selenium_stealth.stealth()` bez parametru `user_agent` UA znovu přepisoval původním (Linux) UA, takže předchozí přepis nepůsobil; nyní se UA předává i do `stealth()`. Ověřit: `driver.execute_script('return navigator.userAgent')` musí vrátit Chrome/<skutečná verze> s Windows NT a `navigator.platform` = Win32. (1. 12. 2026: v sandboxu bez nainstalovaného Chrome nelze ověřit; připraven prompt pro CLI AI.)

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
- **Celkem otevřeno: 28**

---

## REVIZE 23. 11. 2026: „Nový Bundle (5 obrazů)“ a „Vlastní obrázky (SOLO → Single produkty)“

Zkontrolováno čtením kódu (`gui/tasks.py`, `automation/super_robot.py`, `gui/templates/generate.html`). Nic z toho nebylo spuštěno; opravy označené níže jako opravené je nutné ověřit (`python -m pytest tests` a ruční běh).

### Opravené chyby (ověřit)
B-2, S-1, S-2, S-3, S-4, B-3, B-8, B-9, S-5 a S-6 ověřeny automatickými testy (1. 12. 2026, 178/178) a odstraněny (historie v gitu).
- [ ] **B-1 Bundle nejde vygenerovat: `TypeError: Client.__init__() got an unexpected keyword argument 'proxies'`** (historie úloh 22. 11. 23:11). Příčina: `groq==0.4.2` je nekompatibilní s `httpx>=0.28`. OPRAVENO v `requirements.txt` (`groq>=0.18`), **je nutné spustit `pip install -U -r requirements.txt` ve `.venv`** a znovu vyzkoušet. Týká se i Generování ze seznamu (SEO texty).
### Neopravené chyby a rizika (potřebují rozhodnutí)
- [ ] **B-4 (P0) Bundle se nedá nahrát na Etsy přes API.** OPRAVENO, varianta A (ověřit): bundle se doručuje jako jediné PDF s klikacím odkazem (`write_link_pdf`, `build_external_delivery`). Na stránce produktu: „Připravit ZIP ke stažení“ (`prepare_download_archive` → `04_Delivery/<SKU>_Full_Print_Files.zip`), pole „Odkaz ke stažení“ (ukládá se do `listing_data.json` → `delivery.download_url`). Bez odkazu se draft bundlu nevytvoří. Nahrání ZIPu na Drive/Dropbox zůstává ruční. Původní popis: Jeden single dává 5 tiskových souborů a 3 ZIPy (~55 MB). Bundle má 5 obrazů × 5 velikostí = 25 souborů, tedy zhruba 15 ZIPů, ale Etsy dovoluje max. 5 souborů po 20 MB. `build_delivery_zips` to správně zablokuje a nahrávání skončí chybou. Návrhy: (a) tiskové soubory bundlu dát na externí úložiště a do ZIPu uložit jen PDF s odkazem, (b) snížit kvalitu JPEG (95 → 85) a velikosti pro bundle, (c) rozdělit bundle na dva až tři listingy. Doporučeno (a). Odhad velikosti vychází z logu singlu, skutečné velikosti ověřit.
- [ ] **B-5 (P1) Tisky ořezávané ze čtverce.** OPRAVENO, varianta A (ověřit): Pollinations generuje 3:4 (1536×2048), tiskové sady podle orientace zdroje (`print_sizes_for`, čtvercové 12×12/16×16/20×20 pro čtvercový zdroj), prompty žádají okraje kolem motivu. Ověřeno testy (1. 12. 2026): `test_print_sizes_for_follows_orientation` (sady podle orientace včetně tolerance ±10 % pro čtverec) a varování při ořezu > 30 % (S-7). Zbývá: živý běh s Pollinations (součást GUI-5). Původní popis: Pollinations generuje 1024×1024 a tisk se ořezává na střed na 16:9, 20:11, 24:13 (~44 % výšky se ztratí) a na 15:20, 16:20 (~25 % šířky). Motiv se může useknout. Návrh: generovat v poměru 3:4 a přidat čtvercové velikosti (např. 12×12, 16×16), případně motiv dogenerovat (outpainting), nebo v GUI dát náhled ořezů.
- [ ] **B-6 (P1) Zvětšení z 1024 px na 7200 px (7×).** OPRAVENO, varianta A (ověřit): výchozí rozlišení 1536×2048 (`config.json` → `image.width/height` přepíše), zvětšení je tedy zhruba 3×. Ověřeno testy (1. 12. 2026): `test_generate_image_uses_config_size` (rozlišení se čte z `config.json`). Nutné ověřit, že plán Pollinations 2048 px zvládne (při chybě 4xx zkus nižší hodnotu v `config.json`) — součást GUI-5. Původní popis: Výsledek je měkký i s UnsharpMask. Návrh: vyšší výchozí rozlišení z Pollinations (např. 2048) nebo AI upscaler (Real-ESRGAN) před tiskem; upozornění v popisu produktu na reálné rozlišení.
- [ ] **S-7 (P2) Poměr stran se neřeší.** ČÁSTEČNĚ HOTOVO (1. 12. 2026): varování při ořezu > 30 % obrazu — `process_high_quality_print` vrací seznam varování (`{velikost}: ořez zahodí ~N % obrazu`), zapisuje se do `warnings` v `listing_data.json` (SOLO i bundle) a loguje se; testy `test_process_high_quality_print_warns_on_big_crop`, `test_solo_records_crop_warnings_in_listing_data`. Doplněno (1. 12. 2026): výběr vyráběných velikostí — config `image.print_sizes` (tokeny typu `12x16`), karta „Tiskové velikosti“ v Nastavení, filtr v `print_sizes_for` (neznámé tokeny se ignorují); testy `test_print_sizes_for_filters_by_config`, `test_settings_print_sizes_saved_and_validated`. Varování z ořezu se zobrazují v detailu produktu. Zbývá: vizuální náhled ořezů v GUI.
- [ ] **S-8 (P2) Průběh jen po souborech.** ČÁSTEČNĚ HOTOVO (1. 12. 2026): průběh po krocích v rámci souboru (tiskové soubory ~20 %, mockupy ~50 %, metadata ~80 %, hotovo 100 %) v `run_solo_mode`. Zbývá: volitelně vícevláknové zpracování.
DOKONČENO (1. 12. 2026, 178/178 testů): mazání souborů z fronty (`tasks.queue_delete`), miniatury ve frontě (`/generate/queue/thumb`), nahrávání přetažením (drag & drop v `base.html`, funguje na všech file inputech — Generovat i Mockupy). Historie v gitu.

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

- [ ] **R-1 Automatický průzkum se skutečnými daty z Etsy** - NAPSÁNO, neověřeno proti živému API. `market_research.discover`: změří kandidátní niky na reálných inzerátech (`listings/active`: počet konkurentů, ceny, velikosti sad z titulků, oblíbení, tagy) a vybere nejlepší. Bez `ETSY_API_KEY` je výsledek výslovně označen jako odhad AI (`data_source = llm_estimate`). Ověřit: v GUI → Generovat → „Jen průzkum“ s nastaveným `ETSY_API_KEY` (a `ETSY_SHARED_SECRET` v `oauth/.env`).
  - *Ověřeno testy (23. 11. 2026):* `tests/test_market_research.py` ověřil `analyze_listings`, `recommend_from_stats`, mockovaného Etsy klienta (odesílání klíče, retry, chybné klíče), discovery s reálnými daty i fallback při absenci/chybě klíče (`data_source = llm_estimate`).
- [ ] **R-2 Bundle podle průzkumu** - NAPSÁNO, neověřeno: `build_bundle` použije `recommended_image_count`, `recommended_price` (EUR), prompty, SEO a klíčová slova z průzkumu; Groq dogeneruje jen to, co chybí; průzkum se uloží do `03_Metadata/market_research.json` a `listing_data.json → research`.
  - *Ověřeno testy (23. 11. 2026):* `tests/test_bundle_from_research.py` ověřil předání počtu obrazů (2–12), cenotvorby, SEO a promptů z průzkumu do `build_bundle`, uložení metadat (`market_research.json` a `listing_data.json`), generování přehledové koláže pro různé počty obrázků i běh bez Groq API při kompletním průzkumu.
- [ ] **R-3 Prompt pro libovolnou AI + import JSON** - NAPSÁNO, neověřeno: stránka Generovat obsahuje prompt (kopírování, stažení `.txt`, volitelné téma), pole pro vložení odpovědi AI, validaci s českými chybami, náhled průzkumu a tlačítko „Vytvořit bundle podle tohoto průzkumu“. Import toleruje ```json bloky, obalení do `research`/`result`, čísla typu `8,90 €` a cizí měny (převod na EUR).
  - *Ověřeno testy (23. 11. 2026):* `tests/test_market_research.py` a `tests/test_bundle_from_research.py` ověřily generování AI promptu (`build_ai_prompt`), parsing volného textu / markdown bloků, normalizaci, převody měn a čísel s čárkou, validaci a integraci do GUI (`/generate` endpoint, formulář importu a náhled).
- [ ] **R-4 Volitelný AI upscale (Real-ESRGAN)** - NAPSÁNO, neověřeno živým během pipeline: integrace `realesrgan-ncnn-vulkan` do `process_high_quality_print` v `super_robot.py`. Konfigurace v `config.json` (`image.upscaler`, `image.upscaler_model`, `image.upscaler_path`). Výchozí hodnota `none` (stávající Lanczos + DETAIL). Při chybě binárky, chybě GPU nebo timeoutu bezpečný návrat na stávající metodu. Jednotkové testy v `tests/test_upscaler.py` otestovaly úspěch, chybějící binárku, selhání i timeout.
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
