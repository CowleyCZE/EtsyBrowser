# EtsyBrowser - TODO List

**Poslední aktualizace:** 17. prosince 2026 (doplněn hybridní plán MCP + OpenAPI serveru pro AI klienty)
**Pravidlo:** 100% hotové úkoly se při aktualizaci odstraňují (historie zůstává v gitu). Částečně hotové zůstávají s poznámkou.
**Stav ověření:** automatické testy (`python -m pytest tests`) prošly (11. 12. 2026: 199/199 včetně testů V-1..V-11, S-7 náhledů ořezů a výběru velikostí — viz git historie), GUI startuje a jeho stránky vrací 200, Chrome se spouští z Pythonu (headless test s example.com). Ověřeno na živém Etsyu (6. 12. 2026, report `docs/cli_report_2026-12-06.md`): připojení k Etsy (automatická obnova tokenu) a vytvoření draftu 4633694877 přes API (8/8 obrázků, `listing_id` v `listing_data.json`). NEOVĚŘENO za běhu s reálnými daty: generování (Groq/Pollinations), zveřejnění (aktivace) draftu, Selenium upload na Etsy, editor šablon, migrace a ruční proklik nových GUI částí (hromadné akce, watchdog, synchronizace, diagnostika, náhledy ořezů).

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

- [x] **GUI-15: Import řídicí vrstvy z GUI** #nová-chyba - importní funkce bodů 23–25 vyvoj.md (`import_products`, `import_product_files`, `import_research_runs`) nešly nikde spustit, takže databázi řídicí vrstvy nešlo založit a inventář lokálního skladu (body 1, 5, 6) neměl vstup. Doplněno (13. 12. 2026): tlačítko „Importovat sklad a výzkumy“ na `/manager` (`POST /manager/import`, CSRF jako ostatní POST akce), report s počty a nesrovnalostmi hned na stránce, import idempotentní a jen čte zdrojové soubory. Test `test_manager_import_z_gui_zalozi_databazi`. Zbývá: majitel po `git pull` import spustí na svém skladu a report použije pro body 1, 5, 6.

- [x] **GUI-16: Nálezy uživatelského testu GUI 13. 12. 2026** #nová-chyba - opraveno lokálně (bez pushe): nesrovnalost draftu (sync report remote_only/fetch_errors, ochrana proti duplicitnímu nahrání přes metadata+registr, atomický zápis vazby, import nemaže etsy_listing_id), /jobs prázdný stav a skloňování, barva odkazů, /migrate prázdný stav, úplné maskování tajemství v Nastavení, jedna aktivní položka navigace, vysvětlení ukázkové grafiky mockupů + štítek panoramatického rámu, validace download odkazu bundlů v /health, srozumitelné texty /uploader (vestavěné selektory, prázdné CSV), diagnostika klíčů (reload .env, Pollinations ping s klíčem, rozlišení 401/403/429), prázdné stavy /manager* a komunikace expirace tokenu. Testy `tests/test_gui_user_test_fixes.py`. Zbývá na majitele: obnova vazby Melníka z registru/logu, import na /manager, download odkazy bundlů 03-B/05-B, klíče/rotace (bod 15), selektory (bod 61), push po schválení.

### AI integrace (Hybridní MCP + OpenAPI server)
- [x] **MCP-1: Servisní vrstva a bezpečnostní základ (`mcp_server/service_layer.py`)** #nová-chyba
  - Zapouzdřit skutečné funkce modulů `manager/` (`db`, `queries`, `pricing`, `analytics`, `opportunities`, `planning`, `publication`, `audit`, `backup`), `gui/` (`products`, `mockups`, `diagnostics`, `tasks`), `automation/` (`etsy_api`, `market_research`, `super_robot`) a `src/` (`jobs`) do typovaných Pydantic funkcí. Přidat `MCP_SERVER_HOST`, `MCP_SERVER_PORT=8765`, `MCP_API_TOKEN`, `MCP_REQUIRE_APPROVAL_FOR_PUBLISH=true` do `.env.example`, načítat přes `core.reload_env()`, logovat přes `src/logger.py` a auditovat volání v `manager/audit.py`.
  - Doplněno (17. 12. 2026): `mcp_server/service_layer.py` — 26 typovaných nástrojů nad manager/ (overview, fronta příležitostí, schválení, KPI, týdenní report, monitoring, záloha DB, sezónní kalendář, blokery publikace, licence, experimenty, cena, náklady, klíčová slova), gui/ (produkty, detail produktu, šablony mockupů, diagnostika, výzkumy, nastavení výzkumu, odhad generování), `src/jobs` (stav úloh) a Etsy API v3 jen čtení (`etsy_shop_info`, `etsy_listing`, `etsy_shop_listings`). Jednotná obálka `MCPToolResult` (pydantic), každé volání se audituje do `change_log` (actor `mcp_server`, citlivé argumenty maskované) a loguje přes `src/logger.py`. `.env.example` doplněn o `MCP_SERVER_HOST/PORT`, `MCP_API_TOKEN`, `MCP_REQUIRE_APPROVAL_FOR_PUBLISH=true` (načtení přes `core.reload_env()`, výchozí bezpečné). Offline testy `tests/test_mcp_service_layer.py` (9) — 378 passed, ruff čistý. Živé/generativní nástroje (Groq, Pollinations, super_robot, zápisy do Etsy) přijdou v MCP-4/5 dle plánu.
- [x] **MCP-2: Hybridní server na portu 8765 (FastMCP Streamable HTTP + FastAPI OpenAPI)** #nová-chyba
  - Doplnit `fastmcp` (nebo oficiální `mcp` SDK) do `requirements.txt`. Vytvořit `mcp_server/server.py` na samostatném portu `8765` (odděleně od lokálního GUI `8080`): vystavit `/mcp` (Streamable HTTP, `stateless_http=True`), `/health`, paralelní REST endpointy `/api/v1/*` s `/openapi.json` a volitelný `stdio` vstup (`python -m mcp_server`) pro lokální CLI klienty. Zabezpečit Bearer tokenem, přidat paralelní start do `start.sh` a dohled `/health` do `gui/watchdog.py`. Offline testy v `tests/test_mcp_server.py`.
  - Doplněno (17. 12. 2026): `mcp_server/server.py` — FastMCP 4.2.10 (přidán do `requirements.txt`), `/mcp` Streamable HTTP stateless s nástroji servisní vrstvy (anotace `readOnlyHint`, zápisy označeny), FastAPI REST `/api/v1/{tool}` + `/openapi.json` + `/health` (bez token), Bearer middleware pro `/mcp` i `/api/v1` z `MCP_API_TOKEN` (prázdný token = jen lokálně, varování v logu). `python -m mcp_server` spustí stdio, `python -m mcp_server.server` HTTP. `start.sh` startuje server paralelně s GUI (log `logs/mcp_server.log`, vypnutí `MCP_AUTOSTART=0`), `gui/watchdog.py` dohledává `/health` opt-in přes `config.json` (`mcp_health: true`, port `MCP_SERVER_PORT`). README doplněn o sekci serveru. Offline testy `tests/test_mcp_server.py` (9): health bez token, 401 bez Bearer, volání nástroje s argumenty, 404 neznámý nástroj, openapi, MCP endpoint, bez-token mód, bez tajemství, watchdog dohled. 378+9 testů, ruff čistý.
- [x] **MCP-3: Čtecí nástroje, `search`/`fetch` a MCP Resources** #nová-chyba
  - Vystavit čtecí nástroje s anotací `ToolAnnotations(readOnlyHint=True)`: povinné `search` a `fetch` (kompatibilita s ChatGPT Deep Research), průzkum trhu, příležitosti, analytika, monitoring, stav úloh, diagnostika a katalog produktů. Přidat MCP Resources (`etsybrowser://rules/pravidla`, katalog produktů, historie úloh, přehled analytiky). Výstupy jako čistý JSON bez tajemství.
  - Doplněno (17. 12. 2026): všechny nástroje servisní vrstvy se registrují s anotací `readOnlyHint` (jen `manager_backup_database` má False). Nové nástroje `search` (prohledá katalog produktů, výzkumy a katalog nástrojů; vrací `{type, id, title, snippet}`) a `fetch_resource` (načte produkt, výzkum, `etsybrowser://rules/pravidla` nebo `etsybrowser://tools/catalog`; neznámé URI odmítne, bez tajemství). MCP Resources: `etsybrowser://rules/pravidla` (text/markdown), `etsybrowser://products/catalog`, `etsybrowser://jobs/history`, `etsybrowser://analytics/overview` (JSON). Testy v `tests/test_mcp_server.py` (15): search podle jména, prázdný dotaz, pravidla bez tajemství, neznámé URI, katalog nástrojů, registrace resources a anotací. 393 testů, ruff čistý.
- [x] **MCP-4: Výrobní a přípravné nástroje (SEO, obrázky, mockupy, import, kalkulace)** #nová-chyba
  - Vystavit nad `service_layer.py` generování SEO (Groq), obrázků (Pollinations), renderování/ukládání mockupů (`gui/mockups.py`), import do `manager/` (`manager/importer.py`), zálohy a cenovou kalkulaci (`manager/pricing.py` nad potvrzenými sazbami). Dlouhé operace spouštět jako asynchronní úlohy přes `src/jobs.py` s vracením `job_id`.
  - Doplněno (17. 12. 2026): nové nástroje — `manager_import_products`/`_product_files`/`_research_runs` (idempotentní importy do řídicí vrstvy), `manager_price_calculate` (nad potvrzenými sazbami, bez nich odmítne), `manager_cloud_backup` (ověřitelný ZIP export), `mockup_render_preview` (base64 JPEG) a `mockup_save_to_product` (lokální zápis do 02_Marketing_Assets), `start_seo_generation` (Groq, text bez zápisu do skladu) a `start_image_generation` (Pollinations) jako asynchronní úlohy vracící `job_id` + `job_result` (stav i výsledek; dict výsledky se přenášejí jako JSON string, protože JobManager ukládá jen primitiva). Zápisy jsou jen lokální (žádné akce na Etsy — ty přijdou v MCP-5 s branami); v `server.py` označeny `readOnlyHint=False`. Testy v `tests/test_mcp_service_layer.py` (20, vše offline s mocky Groq/Pollinations a úlohami v tmp): idempotence importu, ruční přepočet poplatků 1,85/8,15 z bodu 37, odmítnutí bez sazeb, ZIP záloha, SEO úloha s mockem i selhání bez klíče, obrázková úloha, base64 náhled, odmítnutí neplatných vstupů. 404 testů, ruff čistý.
- [x] **MCP-5: Zápisové/publikační nástroje a vynucení schvalovacích bran** #nová-chyba
  - Vystavit zápisy do `manager/` a Etsy API v3 (`automation/etsy_api.py`: draft, obrázky, soubory, sync) s anotací `readOnlyHint=False`, výchozím `dry_run=True` a striktním vynucením 30denních jednorázových schvalovacích bran + licenční evidence z `manager/audit.py` a `automation/etsy_api.py` (publikace, změna ceny a mazání bez schválení majitele zablokovány, napojení na schvalovací frontu). Offline testy pro brány i odmítnutí neautorizovaných zápisů.
  - Doplněno (17. 12. 2026): nástroje `manager_request_approval` (zařadí žádost do schvalovací fronty, requested_by `mcp_server`), `manager_transition_idea_to_production` (brána výroby, bod 34), `manager_apply_price_change` (brána ceny, bod 41 — jen lokální evidenci), `start_etsy_draft` (dry_run=True výchozí; předkontrola schválení výroby/publikace u evidovaných produktů, nahrání jako úloha přes `gui/tasks.publish_draft`, brány navíc vynucuje `automation/etsy_api.py`), `start_etsy_sync` (úloha), `etsy_activate_listing` (dry_run výchozí; publikační brána z `manager/publication.py` + `MCP_REQUIRE_APPROVAL_FOR_PUBLISH`; fail closed u neevidovaných listingů) a `etsy_delete_draft` (vyžaduje schválení mazání). Rozhodnutí o schváleních MCP nevystavuje (jen majitel v GUI). Všechny zápisové nástroje mají `readOnlyHint=False`. Testy v `tests/test_mcp_service_layer.py` (31): fronta schválení, odmítnutí bez schválení (výroba, cena, aktivace, mazání), průchod se schválením, dry-run bez volání Etsy, předkontroly, přepínač env. 415 testů, ruff čistý.
- [x] **MCP-6: Vzdálený HTTPS tunel, instrukce a dokumentace napojení** #nová-chyba
  - Zdokumentovat v `docs/mcp-a-ai-konektory.md`, `README.md` a `docs/changelog-systemu.md` vystavení portu `8765` přes bezplatný Cloudflare Tunnel (`cloudflared`, volitelně Cloudflare Access) a postup napojení pro ChatGPT, Mistral Le Chat, Perplexity, Muse.AI (MCP i OpenAPI) a Gemini. Vytvořit přenositelný `SKILL.md` a aktualizovat `AGENTS.md` + `AI-INSTRUKCE.md` o pravidla volání MCP/OpenAPI nástrojů.
  - Doplněno (17. 12. 2026): `docs/mcp-a-ai-konektory.md` — popis endpointů a nástrojů, bezpečnost (token, brány, lokalita), lokální napojení (stdio/OpenAPI/MCP HTTP), Cloudflare Tunnel krok za krokem (dočasný i stálý s vlastní doménou, volitelný Access) a tabulka napojení pro ChatGPT, Le Chat, Perplexity, Muse.AI a Gemini včetně ověření spojení přes `search`+`fetch_resource`. Přenositelný `mcp_server/SKILL.md` pro AI agenty. README doplněn odkazem, `AGENTS.md` + `AI-INSTRUKCE.md` aktualizovány dohromady (pravidla volání MCP/OpenAPI, dry_run výchozí, brány), `docs/changelog-systemu.md` rozšířen o v2.6. Samotné spuštění tunelu na stroji majitele je manuální krok (dokumentace ho popisuje; `cloudflared` není v repozitáři).

---

## P3 - NÍZKÁ PRIORITA

- [x] **Sjednotit jazyk kódové báze** - Zvolit jednu konvenci (např. CZ pro logy a UI, EN pro docstrings).
  - Doplněno (17. 12. 2026): zvolena konvence CZ pro logy, UI, docstringy i komentáře (majorita kódu už CZ; názvy polí Etsy a technické termíny v originále) — zapsáno do PROJECT_INSTRUCTION.md + AI-INSTRUKCE.md (jeden commit). Přeloženo ~40 anglických logových zpráv v `src/uploader.py`, `src/fill_csv.py`, `src/browser_utils.py`; GUI, manager/, automation/ a mcp_server/ už česky byly. Testy nevisí na přeložených zprávách; 415 passed, ruff čistý. Zbývající názvy (When made, Digital, Dry-run, Product ID) jsou názvy polí/terminy, ne míšení jazyka.
- [ ] **User-agent nesedí s verzí prohlížeče — částečně vyřešeno, zbytek splyne s ověřením na Windows** - Pozn.: stealth chování bylo 12. 12. 2026 odstraněno (bod 60 vyvoj.md), kód žádný `build_user_agent` ani přepis UA už vůbec neobsahuje (ověřeno grepy 17. 12. 2026) — prohlížeč tedy hlásí svůj skutečný UA a mismatch kódem nemůže vzniknout. Ověřeno headless Chrome z Pythonu (17. 12. 2026, Linux): `navigator.userAgent` vrací skutečnou hlavní verzi (Chrome 159), Selenium z Pythonu funguje. Zbývá jednorázově ověřit na Windows majitele (`navigator.platform` = Win32, UA s Windows NT) — ideálně u příležitosti ručního prokliku GUI-11; poté bod odstranit.

---

## P4 - DLOUHODOBÉ

- [ ] **Přejít ze Selenium na oficiální Etsy API v3 všude** - `automation/etsy_api.py` umí draft, obrázky a automatickou obnovu tokenu. Selenium upload podléhá banům a změnám Etsy UI; udržovat jen jako fallback.
- [ ] **Vyplnit src/selectors.json reálnými selektory** - šablona je prázdná (všechny `primary: ""`), takže Selenium běží jen na `DEFAULT_SELECTORS`. Spustit Selector Recorder a commitnout výsledek.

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
