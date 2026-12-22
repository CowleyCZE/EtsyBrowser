# EtsyBrowser - TODO List

**Poslední aktualizace:** 22. prosince 2026 (audit funkcí: nové nálezy jsou body 91–119 ve vyvoj.md, záznam v docs/audit-funkci-2026-12-22.md; hotové body archivovány)
**Pravidlo:** 100% hotové úkoly se při aktualizaci odstraňují (historie zůstává v gitu). Částečně hotové zůstávají s poznámkou.
**Stav ověření:** automatické testy (`python -m pytest tests`) prošly 22. 12. 2026: 440 passed, ruff (E9,F63,F7,F82) čistý, na mainu `0f5716a`, GUI startuje a jeho stránky vrací 200, Chrome se spouští z Pythonu (headless test s example.com). Ověřeno na živém Etsyu (6. 12. 2026, report `docs/cli_report_2026-12-06.md`): připojení k Etsy (automatická obnova tokenu) a vytvoření draftu 4633694877 přes API (8/8 obrázků, `listing_id` v `listing_data.json`). NEOVĚŘENO za běhu s reálnými daty: generování (Groq/Pollinations), zveřejnění (aktivace) draftu, Selenium upload na Etsy, editor šablon, migrace a ruční proklik nových GUI částí (hromadné akce, watchdog, synchronizace, diagnostika, náhledy ořezů).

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

---

## P2 - GUI: FUNKCE (cíl: ovládat z jednoho místa vše, co aplikace umí)

Poznámka: GUI poběží lokálně na tvém počítači (`127.0.0.1`), klíče a hesla se do prohlížeče nikdy neposílají. Selenium upload otevírá reálné okno Chrome; 2FA/captchu musí uživatel vyřešit ručně.

- [ ] **GUI-8: Mockupy** - OVĚŘENO uživatelem v prohlížeči (nahrání obrázku nebo `TEST_ART_PATH`, výběr šablony s miniaturami a stavem konfigurace, náhled stejnou funkcí `render_mockup` jako při generování, stažení v plné velikosti). Doplněno (11. 12. 2026): výběr obrázku z fronty `_To_Edit` (`POST /mockups/art/from-queue`), ze zdrojů produktu ze skladu (`00_Master_Source.png` u Single, `00_Masters/*` u Bundle, `POST /mockups/art/from-product`, ochrana proti cestě mimo produkt) a uložení mockupu přímo do `02_Marketing_Assets` produktu (`POST /mockups/save`, číslovaný název `NN_Mockup_<šablona>.jpg`, atomický zápis). Testy `test_mockup_preview_and_download`, `test_mockup_queue_product_sources_and_save` (199/199, offline). Zbývá ruční proklik nových částí v prohlížeči.
- [ ] **GUI-9: Editor šablon (kalibrace rohů)** - NAPSÁNO, neotestováno v prohlížeči (`/mockups/editor`): klikání 4 rohů (perspektiva) nebo 2 rohů (obdélník), přetahování bodů, výběr/založení kategorie, uložení do `mockup_templates.json`, smazání konfigurace. Test `test_template_editor_saves_validates_and_removes` prošel (6. 12. 2026, 159/159). Zbývá ruční ověření v prohlížeči a poté úklid (`data/mereni.html`, `run_config_server` v `super_robot.py`).
- [ ] **GUI-11: Selenium dávkový upload a CSV** - NAPSÁNO (`/uploader`, `gui/csvtools.py`): editor `products.csv` (přidání, mazání, validace, sloupec `digital_files`, upozornění na chybějící soubory, import produktů ze skladu), spuštění uploaderu jako úlohu (viditelné okno / headless, zrušení zavře prohlížeč), ovládání Selector Recorderu z GUI. OTESTOVÁNO 23. 11.: přihlášení, fotky, kategorie Digital Prints + typ Digital, texty, štítky, radia, uložení konceptu (1/1). Chyba „Uh oh! page not found" opravena na `/your/shops/<obchod>/tools/listings/create` (přepsatelné `new_listing_url` v `config.json`), neověřeno. Testy `test_uploader_csv_editor_and_run` a `test_uploader_warehouse_import_and_recorder` prošly (6. 12. 2026, 159/159, offline). Zbývá ověření na reálném Etsy (koncept), případně přepsat `src/selectors.json` (soubor je stále prázdný) a import ze skladu vyzkoušet na reálných produktech.
- [ ] **GUI-14: Postupné nasazení** - doporučené pořadí: (1) kostra + dashboard + připojení k Etsy + nastavení, (2) sklad produktů + publikace, (3) generování a SOLO, (4) mockupy a editor šablon, (5) uploader, archivace, logy

### AI integrace (Hybridní MCP + OpenAPI server)

MCP-1 až MCP-6 hotové a archivované 22. 12. 2026 (historie v gitu); navazující body pro Muse jsou 110–119 ve vyvoj.md.

---

## P3 - NÍZKÁ PRIORITA

- [ ] **User-agent nesedí s verzí prohlížeče — částečně vyřešeno, zbytek splyne s ověřením na Windows** - Pozn.: stealth chování bylo 12. 12. 2026 odstraněno (bod 60 vyvoj.md), kód žádný `build_user_agent` ani přepis UA už vůbec neobsahuje (ověřeno grepy 17. 12. 2026) — prohlížeč tedy hlásí svůj skutečný UA a mismatch kódem nemůže vzniknout. Ověřeno headless Chrome z Pythonu (17. 12. 2026, Linux): `navigator.userAgent` vrací skutečnou hlavní verzi (Chrome 159), Selenium z Pythonu funguje. Zbývá jednorázově ověřit na Windows majitele (`navigator.platform` = Win32, UA s Windows NT) — ideálně u příležitosti ručního prokliku GUI-11; poté bod odstranit.

---

## P4 - DLOUHODOBÉ

- [ ] **Přejít ze Selenium na oficiální Etsy API v3 všude** - `automation/etsy_api.py` umí draft, obrázky a automatickou obnovu tokenu. Selenium upload podléhá banům a změnám Etsy UI; udržovat jen jako fallback.
- [ ] **Vyplnit src/selectors.json reálnými selektory** - šablona je prázdná (všechny `primary: ""`), takže Selenium běží jen na `DEFAULT_SELECTORS`. Spustit Selector Recorder a commitnout výsledek.

---

## Audit funkcí 22. 12. 2026 — nové nálezy ve vyvoj.md

Kompletní audit (GUI 75 rout vs. MCP 46 nástrojů, jádro, MCP server,
testy/CI/dokumentace) je v docs/audit-funkci-2026-12-22.md. Nálezy
jsou zapsané jako body 91–119 ve vyvoj.md (jeden zdroj pravdy, tady
se neduplikují). Nejurgentnější: uniklý klíč geminigen.ai a debug
skripty (91, 92), kalibrační server na 0.0.0.0 bez autentizace (93),
Selenium publikace bez brány (94), fail-open brány API (95, 96),
rozbitý MCP nástroj a oddělené úlohy GUI/MCP (100, 101) a kompletní
ovládání projektu z Muse po fázích (110–119).

---

## STATISTIKA

- P0 (Kritické): 2
- P1 (Důležité): 1
- P2 (GUI a AI/MCP): 4
- P3 (Nízké): 1
- P4 (Dlouhodobé): 2
- **Celkem otevřeno: 10**

---

## POKYNY PRO AI

1. **Priorita:** P0 > P1 > P2 > P3 > P4
2. **Odškrtávání:** Změňte `- [ ]` na `- [x]` pro hotové úkoly
3. **Úklid:** Dokončené úkoly při aktualizaci dokumentu odstraňte (historie zůstává v gitu)
4. **Přidávání:** Nové úkoly přidejte na konec příslušné sekce s `#nová-chyba`
5. **Formát:** Udržujte stejný formát pro konzistenci
6. **Postup:** Před pokračováním ověřte, že naposledy označený bod skutečně funguje (spuštění/test), teprve pak pokračujte dalším bodem
