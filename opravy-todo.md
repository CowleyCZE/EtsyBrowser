# EtsyBrowser - TODO List

**Poslední aktualizace:** 11. prosince 2026
**Pravidlo:** 100% hotové úkoly se při aktualizaci odstraňují (historie zůstává v gitu). Částečně hotové zůstávají s poznámkou.
**Stav ověření:** automatické testy (`python -m pytest tests`) prošly (11. 12. 2026: 181/181 včetně testů výběru obrázku z fronty/ze skladu a uložení mockupu k produktu), GUI startuje a jeho stránky vrací 200, Chrome se spouští z Pythonu (headless test s example.com), stránka Mockupy byla ručně vyzkoušena. Ověřeno na živém Etsyu (6. 12. 2026, report `docs/cli_report_2026-12-06.md`): připojení k Etsy (automatická obnova tokenu) a vytvoření draftu 4633694877 přes API (8/8 obrázků, `listing_id` v `listing_data.json`). NEOVĚŘENO za běhu s reálnými daty: generování (Groq/Pollinations), zveřejnění (aktivace) draftu, Selenium upload na Etsy, editor šablon, migrace a veškeré „napsáno“ níže.

---

## P0 - KRITICKÉ (Okamžitá akce)

### Bezpečnost
- [ ] **Zneplatnit uniklý Pollinations klíč `sk_SbG7...`** - ZBÝVÁ NA UŽIVATELE #nová-chyba
  - Klíč byl odstraněn z kódu i z historie gitu, ale musí být zrušen v Pollinations UI (revokace původního tokenu).
- [ ] **Rotace přihlašovacích údajů** - ZBÝVÁ NA UŽIVATELE #nová-chyba
  - Obsah kořenového `.env` (heslo k Etsy účtu, Groq a Pollinations klíč) i `oauth/.env` (shared secret) byl zobrazen v AI konverzaci. Změnit heslo k Etsy a vygenerovat nové API klíče.
  - Smazat složku `_to_delete/` (starý Next.js scaffold a duplicitní `oauth/env`). Ověřit `git status`.

---

## P1 - DŮLEŽITÉ (Vysoká priorita)

### Správnost publikace na Etsy
Pozn.: zveřejnění (aktivace) draftu přes Etsy API není zatím otestováno proti živému Etsyu.

- [ ] **Write timeout při nahrávání velkého digitálního souboru (`Part2.zip`)** - OPRAVENO (ověřit na živém uploadu) #nová-chyba
  - Příznaky (6. 12. 2026, draft 4633694877): `Part1.zip` i `Part3.zip` prošly, `Part2.zip` selhal 3× na `TimeoutError('The write operation timed out')` i při opakovaném pokusu; ostatní soubory stejné velikosti prošly. `requests` timeout (5, 300) s zahrnuje i odesílání těla požadavku — pomalý upload ~20 MB může 300 s překročit.
  - OPRAVENO v `automation/etsy_api.py`: `FILE_UPLOAD_TIMEOUT` zvýšen na (10, 900) a čtecí/zápisovou složku lze přepsat proměnnou `ETSY_FILE_UPLOAD_TIMEOUT` (sekundy) — čteno při každém pokusu, takže stačí nastavit v `.env` a udělat `core.reload_env()`. Nové testy `tests/test_etsy_file_upload.py`. Ověřit opakovaným nahráním `Part2.zip` na draft (případně nastavit `ETSY_FILE_UPLOAD_TIMEOUT` výš).

- [ ] **Dokončit nebo smazat draft 4633694877 na Etsy** - ZBÝVÁ NA UŽIVATELE #nová-chyba
  - Na draftu z 6. 12. 2026 chybí `Part2.zip` (2/3 digitálních souborů); NEZVEŘEŇOVAT. V Etsy UI ho ručně dokončete (nahrát chybějící soubor) nebo smažte.

---

## P2 - GUI: FUNKCE (cíl: ovládat z jednoho místa vše, co aplikace umí)

Poznámka: GUI poběží lokálně na tvém počítači (`127.0.0.1`), klíče a hesla se do prohlížeče nikdy neposílají. Selenium upload otevírá reálné okno Chrome; 2FA/captchu musí uživatel vyřešit ručně.

- [ ] **GUI-8: Mockupy** - OVĚŘENO uživatelem v prohlížeči (nahrání obrázku nebo `TEST_ART_PATH`, výběr šablony s miniaturami a stavem konfigurace, náhled stejnou funkcí `render_mockup` jako při generování, stažení v plné velikosti). Doplněno (11. 12. 2026): výběr obrázku z fronty `_To_Edit` (`POST /mockups/art/from-queue`), ze zdrojů produktu ze skladu (`00_Master_Source.png` u Single, `00_Masters/*` u Bundle, `POST /mockups/art/from-product`, ochrana proti cestě mimo produkt) a uložení mockupu přímo do `02_Marketing_Assets` produktu (`POST /mockups/save`, číslovaný název `NN_Mockup_<šablona>.jpg`, atomický zápis). Testy `test_mockup_preview_and_download`, `test_mockup_queue_product_sources_and_save` (181/181, offline). Zbývá ruční proklik nových částí v prohlížeči.
- [ ] **GUI-9: Editor šablon (kalibrace rohů)** - NAPSÁNO, neotestováno v prohlížeči (`/mockups/editor`): klikání 4 rohů (perspektiva) nebo 2 rohů (obdélník), přetahování bodů, výběr/založení kategorie, uložení do `mockup_templates.json`, smazání konfigurace. Test `test_template_editor_saves_validates_and_removes` prošel (6. 12. 2026, 159/159). Zbývá ruční ověření v prohlížeči a poté úklid (`data/mereni.html`, `run_config_server` v `super_robot.py`).
- [ ] **GUI-11: Selenium dávkový upload a CSV** - NAPSÁNO (`/uploader`, `gui/csvtools.py`): editor `products.csv` (přidání, mazání, validace, sloupec `digital_files`, upozornění na chybějící soubory, import produktů ze skladu), spuštění uploaderu jako úlohu (viditelné okno / headless, zrušení zavře prohlížeč), ovládání Selector Recorderu z GUI. OTESTOVÁNO 23. 11.: přihlášení, fotky, kategorie Digital Prints + typ Digital, texty, štítky, radia, uložení konceptu (1/1). Chyba „Uh oh! page not found“ opravena na `/your/shops/<obchod>/tools/listings/create` (přepsatelné `new_listing_url` v `config.json`), neověřeno. Testy `test_uploader_csv_editor_and_run` a `test_uploader_warehouse_import_and_recorder` prošly (6. 12. 2026, 159/159, offline). Zbývá ověření na reálném Etsy (koncept), případně přepsat `src/selectors.json` (soubor je stále prázdný) a import ze skladu vyzkoušet na reálných produktech.
- [ ] **GUI-14: Postupné nasazení** - doporučené pořadí: (1) kostra + dashboard + připojení k Etsy + nastavení, (2) sklad produktů + publikace, (3) generování a SOLO, (4) mockupy a editor šablon, (5) uploader, archivace, logy

---

## P3 - NÍZKÁ PRIORITA

- [ ] **Sjednotit jazyk kódové báze** - mix CZ/EN v log zprávách, docstringách a README. Zvolit jednu konvenci (např. CZ pro logy a UI, EN pro docstrings).
- [ ] **User-agent (OPRAVENO v `src/browser_utils.py`, neověřeno spuštěním; po reálném uploadu bod odstranit) nesedí s verzí prohlížeče** - UA se sestavuje ze skutečné hlavní verze Chrome (`build_user_agent`). Dodatečně opraveno: `selenium_stealth.stealth()` bez parametru `user_agent` UA znovu přepisoval původním (Linux) UA; nyní se UA předává i do `stealth()`. Ověřit: `driver.execute_script('return navigator.userAgent')` musí vrátit Chrome/<skutečná verze> s Windows NT a `navigator.platform` = Win32.

---

## P4 - DLOUHODOBÉ

- [ ] **Přejít ze Selenium na oficiální Etsy API v3 všude** - `automation/etsy_api.py` umí draft, obrázky a automatickou obnovu tokenu. Selenium upload podléhá banům a změnám Etsy UI; udržovat jen jako fallback.
- [ ] **Vyplnit src/selectors.json reálnými selektory** - šablona je prázdná (všechny `primary: ""`), takže Selenium běží jen na `DEFAULT_SELECTORS`. Spustit Selector Recorder a commitnout výsledek.

---

## STATISTIKA

- P0 (Kritické): 2
- P1 (Důležité): 2
- P2 (GUI): 4 + S-7 = 5
- P3 (Nízké): 2
- P4 (Dlouhodobé): 2
- Nová vylepšení (V): 11
- **Celkem otevřeno: 24**

---

## REVIZE 23. 11. 2026: zbývající položka

- [ ] **S-7 (P2) Poměr stran se neřeší.** Portrétní zdroj se ořezává na široké formáty a naopak. Návrh: náhled ořezů v GUI, výběr vyráběných velikostí a varování, když by se ořezalo víc než 30 % obrazu. ČÁSTEČNĚ HOTOVO (6. 12. 2026): varování při ořezu >30 % obrazu implementováno — `crop_loss_fraction`/`crop_warnings_for` v `super_robot.py`, `process_high_quality_print` ho vrací a zapisuje do `warnings` v `listing_data.json` (SOLO i bundle), fronta v GUI ho ukazuje (endpoint `/generate/queue/crops`). Testy: `test_crop_loss_fraction_and_warnings`, `test_process_high_quality_print_reports_crop_warnings`, `test_solo_stores_crop_warnings_in_listing_data`, `test_queue_crop_warnings_endpoint` (177/177). ZBÝVÁ: grafický náhled ořezů (obrázky) a výběr vyráběných velikostí v GUI.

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
  - Přínos: Uživatel nemusí ručně obnovovat stránku (F5), když běží generování bundlu (řádně minuty) nebo zpracování fronty. Dashboard, `/jobs` i detail úlohy se samy aktualizují a při dokončení se zobrazí oznámení (toast / notifikace prohlížeče), i když je uživatel na jiné stránce GUI.
  - Princip: Endpoint `/jobs/api` už existuje — malý JS (`setInterval` + `fetch`) v `base.html`, který při běžící úloze polluje JSON a překresluje progress bar + stav; při přechodu do `done`/`failed` flash zpráva nebo Notification API. Žádná změna backendu.
- [ ] **V-2: Automatické zpracování fronty (watchdog složky `_To_Edit`)**
  - Přínos: Uživatel jen přetáhne obrázky do fronty a aplikace je sama zpracuje na Single produkty — bez klikání na „Zpracovat frontu“. Zrychlí rutinní práci na minimum.
  - Princip: Opt-in přepínač v Nastavení + dlouhotrvající „watchdog“ zadání do `src/jobs.py`, které každých ~30 s zkontroluje frontu a při nových souborech zavolá stávající `run_solo_mode(interactive=False)`; v GUI ukazatel, že auto-mód běží.
- [ ] **V-3: Hromadné akce ve skladu produktů (bulk)**
  - Přínos: „Připravit ZIP“ a „Nahrát jako draft“ dnes jdou jen u jednoho produktu. Zaškrtnutím více produktů se dávka zpracuje jako jedna úloha na pozadí — příprava 10 bundlů na publikaci je jedno kliknutí.
  - Princip: Checkboxes v `products.html` + nový endpoint `POST /products/bulk`, který projde vybrané produkty a zavolá stávající `prepare_archive_zip` / `publish_draft` v jedné úloze `src/jobs.py` s per-produktem progress a souhrnem chyb.
- [ ] **V-4: Synchronizace stavů listingů z Etsy**
  - Přínos: Lokální stav („nový / draft na Etsy / publikováno“) se může rozejít s realitou při ručních úpravách na Etsy. Tlačítko „Synchronizovat s Etsy“ zpřesní stavy všech produktů s `listing_id` a odhalí i ručně smazané/deaktivované listingy.
  - Princip: Nová funkce v `automation/etsy_api.py` postavená na existujícím `get_shop_listings`/`get_listing` (stav, title, cena), aktualizace `listing_data.json` (atomický zápis) a přehledová tabulka rozdílů v GUI.
- [ ] **V-5: Zdravotní přehled („Co je potřeba dokončit“)**
  - Přínos: Varování se dnes schovávají uvnitř jednotlivých produktů (`seo_generated: false`, `warnings` u ořezů/mockupů, `files_uploaded: false`). Jedna stránka ukáže všechny nekompletní produkty najednou — vidí se, co před publikací opravit, bez proklikávání skladu.
  - Princip: Při výpisu produktů (`core.list_products`) číst `listing_data.json` (už se načítá kvůli titulku) a agregovat `warnings` + příznaky; nová stránka `/health` nebo filtr ve skladu („jen s varováními“).
- [ ] **V-6: Odhad nákladů a času před spuštěním generování**
  - Přínos: Před spuštěním bundlu uživatel uvidí, kolik obrázků/tiskových souborů/SEO dotazů se vygeneruje a orientací jak dlouho to potrvá (a kolik kredity Pollinations/Groq zhruba spotřebují) — méně překvapení, lepší rozhodnutí „jen průzkum“ vs. celý bundle.
  - Princip: Čistá výpočetní funkce (počet obrazů × 5 tisků × 8 mockupů × SEO volání z `config.json`), zobrazená v názvu tlačítka nebo pod ním na `generate.html`; rozšíření stávajícího textu „Spotřebuje kredity“ na konkrétní čísla.
- [ ] **V-7: Stránka Diagnostika (jedno kliknutí = „je vše připraveno?“)**
  - Přínos: Špatný klíč, vypršelý token nebo chybějící binárka upscaleru se dnes projeví až uprostřed generování (ztracené minuty i kredity). Diagnostika hned na začátku ověří Groq klíč, dostupnost Pollinations, platnost Etsy tokenu, existenci upscaleru a volné místo na disku.
  - Princip: Nová stránka `/diagnostics` s lehkými kontrolami (hlavičky, ping endpointů s krátkým timeoutem, `Path.exists()`, `shutil.disk_usage`) ve stylu stávajícího „Testovat spojení“ na `/etsy`; výsledky jako seznam ✓/✗ s tipem, co doplnit v Nastavení.
- [ ] **V-8: Editace zbývajícího configu v GUI (obrázky, upscaler, pravidla průzkumu)**
  - Přínos: Velikost generovaného obrázku, upscaler a limity průzkumu trhu (min/max cena, počet testovaných nik, kurzy) se dají dnes měnit jen ruční editací `config.json`. V Nastavení je uživatel přepne bez restartu (config se načítá líně přes `reload_config()`).
  - Princip: Rozšířit `apply_settings`/`settings_view` v `gui/core.py` o sekce `image.*` a `research.*` (validace čísel přes stávající `_num`), nová pole do `settings.html`; žádné změny v automatizaci.
- [ ] **V-9: Export přehledu produktů do CSV**
  - Přínos: Jedním kliknutím stáhne tabulku všech produktů (SKU, titulek, cena, stav, tagy, listing_id) — pro daňové/obchodní přehledy, kontrolu tagů i hledání duplicit mimo aplikaci.
  - Princip: Endpoint `/products/export.csv`, který projde stejná data jako `core.list_products` a vrátí CSV (`utf-8`, `newline=""` dle projektových zvyklostí); tlačítko ve skladu.
- [ ] **V-10: „Vytvořit podobný produkt“ z detailu produktu**
  - Přínos: Když se produktu daří, jedním klikem se spustí nový bundle se stejným tématem/stylem (téma, klíčová slova a styl se předvyplní z `listing_data.json`/`research` původního produktu) — zrychlí rozšiřování úspěšných nik.
  - Princip: Tlačítko v `product.html` → odkaz na `/generate?theme=…` (předvyplněný formulář) nebo přímé volání `generate_bundle(theme)`; téma se vytáhne z uloženého `research.bundle_theme` nebo titulku.
- [ ] **V-11: Řazení a výběr ve frontě SOLO (zpracovat jen vybrané, změnit pořadí)**
  - Přínos: Fronta se dnes zpracovává celá v pevném pořadí. Uživatel si vybere, které obrázky zpracovat teď (např. jen ty s vyplněným tématem) a v jakém pořadí — užitečné pro „jistě úspěšné“ kusy nebo šetření kreditů.
  - Princip: Checkboxes + tlačítka „nahoru/dolů“ v `queue-item` (pořadí uložit do `topics.json` nebo vedlejšího JSON ve frontě); endpoint `/generate/solo` už přijímá explicitní seznam `file_N`, takže jde jen o filtrování seznamu v GUI.
