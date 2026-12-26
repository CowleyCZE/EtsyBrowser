# Changelog dokumentu systému (bod 74)

Změny oproti dokumentu systému se zapisují jako nové verze zde; historie
se nepřepisuje. Každý záznam uvádí datum, verzi, co se změnilo a kde je
změna doložená (kód, dokument nebo commit). Pracovní název celku
„StorkPilot AI Etsy Manager“ zatím čeká na potvrzení majitele.

## v1.0 — specifikace AI Etsy Manager (11. 12. 2026)

- Původní specifikace majitele: centrální systém pro průzkum trhu, výběr
  produktů, správu digitálního Etsy obchodu a vyhodnocení prodejů.
- Sortiment: digitální obrazy/wall-art, PDF plánovače, šablony, grafické
  prvky; trh Evropa; rozpočet na nástroje pokud možno 0 € (poplatky Etsy
  nulové nejsou).

## v2.0 — AI Etsy Manager + EtsyBrowser (11. 12. 2026)

- EtsyBrowser se nepřepisuje; zůstává výkonným jádrem a nad ním vzniká
  řídicí vrstva (evidence, skórování příležitostí, schvalování, ceny a
  zisk, analytika, experimenty).
- Lokální SQLite místo NocoDB; produktové soubory zůstávají ve skladu,
  databáze eviduje metadata a cesty.
- Wall-art je první produktová řada; další typy až po ověření prodejů.
- Čtyři produkty ze specifikace jsou kandidáti ke skórování, ne schválený
  výrobní plán. AI doporučuje a připravuje; výroba, publikace, cena a
  mazání vyžadují schválení majitele.
- Typy informací: naměřené, pozorování, výpočet, odhad, hypotéza,
  neznámé. Žádné záruky prodejů ani pozic ve vyhledávání.
- Etapy implementace 0–7 převedeny do `vyvoj.md` (85 bodů) a
  `prompt-hlavni-ai.md`.

## v2.1 — rozhodnutí a implementace řídicí vrstvy (12. 12. 2026)

- Rozhodnutí majitele: SQLite (bod 7), hybridní úložiště se zálohami do
  cloudu včetně Google Drive (bod 9), Selenium jen omezený fallback
  s útlumem (bod 13). Všechny drafty na Etsy majitel odstranil (bod 16);
  body 14–15 (klíče) majitel odložil a blokují živé generování/publikaci.
- Implementováno a nahráno do `main`: návrh řídicí vrstvy a schéma
  24 tabulek s migracemi (body 8, 10–12, 21–22), Etapa 1 importy/GUI/
  schvalování/zálohy (23–28), Etapa 2 Opportunity Engine (29–36),
  Etapa 3 ceny a brána ceny (38–41), sazby CZ/EUR potvrzené majitelem a
  Etapa 4 analytika (37, 42–46).
- Sazby CZ (bez DIČ, listování v EUR): listing 0,20 USD, transakční
  6,5 %, platební 4 % + 0,30 EUR, regulatorní žádný, DPH na poplatcích
  21 %; seeduje `manager.pricing.seed_confirmed_fee_rates_cz`.

## v2.2 — lokální dokončení etap 5–7, testů a dokumentace (12. 12. 2026, bez pushe)

- Lokálně, zatím bez nahrání do `main` (majitel schválí najednou):
  experimenty/sezónní/marketingový plán, checklisty nových typů
  produktů, lokalizace a verze listingů, publikační brána, audit
  API vs. Selenium a fallback bez stealth s měřením využití.
- Testovací strategie a baseline v `docs/testovaci-strategie.md`;
  dokumentace bodů 69–74 (README, manuál, setup, instrukce, datový
  slovník, runbook, tento changelog).
- Schéma databáze má po migracích v1–v6 celkem 29 tabulek řídicí vrstvy
  plus `schema_migrations`; datový slovník je v
  `docs/datovy-slovnik.md`.
- Stále čeká na majitele: manuální body ve `vyvoj.md` (klíče a rotace,
  oprávnění API, živá ověření uploadu/aktivace, inventář lokálního
  skladu, licence, selektory, lokalizace, první publikace).

## v2.3 — opravy z celkové kontroly (12. 12. 2026, lokálně, bez pushe)

- Cloud export: denylist vzorů tajemství (`*token*`, `credentials*`,
  `*.p12`, `*.pem`, `*.key`, `id_rsa*`, `.env*`, `config.json`) –
  `etsy_tokens.json` ani `credentials.json` se do balíčku nedostanou;
  `.gitignore` kryje `data/cloud-export/` a WAL/SHM soubory databáze.
- `MANAGER_DB_PATH` respektují jednotně GUI dotazy, monitoring, zálohy
  i cloud export (jediné místo: `manager.backup.manager_db_path`).
- Monitoring nikdy nevyhodí výjimku kvůli stavu prostředí a klíče
  hledá i v `.env` / `oauth/.env`; poškozená databáze na stránkách
  `/manager*` ukáže srozumitelnou chybovou stránku místo 500 a neplatné
  období upozornění. `/manager/monitoring` doplněn do přehledů
  v README/manual/setup i obou instrukčních souborech.
- GUI aktivace vynucuje publikační bránu `assert_can_publish`
  (mapování složky na listing v DB; bez záznamu/licence/schválení se
  odmítne), mazání evidovaného produktu vyžaduje schválení deletion.
  Dokumentace poctivě uvádí, že přímé API/Selenium cesty mimo GUI
  bránu technicky neověřují.
- Selenium uploader: single režim respektuje `--dry-run` (nic
  nenahrává) a skutečné použití loguje jako bulk; testy blokují
  i DNS (`getaddrinfo`) a `connect_ex`; `ruff` je v `requirements.txt`.

## v2.4 — vylepšení 1–10 z kontroly (12. 12. 2026, lokálně, bez pushe)

- Schvalovací akce v GUI (`/manager/approvals`), jednotné
  spotřebování a 30denní expirace všech schválení včetně zneplatnění
  po pře-skórování; brány i v přímých API cestách `automation/`
  (aktivace, mazání draftu, změna ceny, tvorba draftu evidovaného
  produktu), neevidované položky s varováním, nečitelná DB blokuje.
- Import CSV návštěvnosti/objednávek z GUI; migrace v7 (CHECK
  constrainty, unikátní indexy, `approvals.expires_at/consumed_at`)
  se zálohou a zachováním dat; CSRF token pro POST akce GUI a migrace
  mimo GET; expirace Etsy tokenu a recence selhaných úloh
  v monitoringu (jen metadata, hodnoty se nezobrazují).
- Úklid mrtvého kódu a neutrální názvy (`scroll_page`,
  `polite_delay`); vyvoj.md: výjimky ze závislostí a opravené
  zastaralé poznámky. Testy 325 → 340, ruff čistý. Detail a stav
  jednotlivých vylepšení: `docs/kontrola-2026-12-12.md`.

## v2.5 — odstranění chybné neověřené vazby (15. 12. 2026, lokálně, bez pushe)

- Bod 87: v detailu produktu lze po potvrzení majitele odstranit
  chybnou neověřenou vazbu na Etsy z metadat (se zálohou), registru
  i databáze včetně `change_log`; ověřená vazba odstranit nejde.
  Na Etsy se nic nemaže. Důvod: synchronizace 15. 12. 2026 ukázala
  3 aktivní listingy a 0 draftů, zatímco metadata dvou produktů
  držela ID neexistujících draftů a blokovala nahrání.

## v2.6 — hybridní MCP + OpenAPI server pro AI klienty (17. 12. 2026)

- MCP-1 až MCP-5: servisní vrstva `mcp_server/service_layer.py` s auditem
  a bez tajemství, hybridní server na portu 8765 (`/mcp` Streamable HTTP,
  `/api/v1/*` + `/openapi.json`, `/health`), nástroje `search`/`fetch_resource`
  a MCP Resources, výrobní nástroje (import, kalkulace, zálohy, SEO/obrázky
  jako úlohy) a zápisy s vynucením schvalovacích bran (dry_run výchozí,
  `MCP_REQUIRE_APPROVAL_FOR_PUBLISH=true`).
- MCP-6: dokumentace napojení (`docs/mcp-a-ai-konektory.md`), přenositelný
  návod pro agenty (`mcp_server/SKILL.md`), aktualizace README, AGENTS.md
  a AI-INSTRUKCE.md. Vzdálený tunel zatím nezprovozněn — čeká na majitele
  (Cloudflare Tunnel + token, viz dokumentace).

## v2.7 — bezpečnost a brány z auditu funkcí (22. 12. 2026, lokálně, bez pushe)

- Body 92–95 a 100–101 z auditu funkcí 22. 12. 2026: debug skripty
  bez klíče v kódu (jen .env, verify=True, __main__ guard) a gitleaks
  sken stromu i historie v CI (historické nálezy přesným fingerprint
  allowlistem do rotace bodu 91); kalibrační server odstraněn (GUI
  editor šablon); Selenium fallback ukládá jen koncepty
  (`publish_listings=true` odmítnuto, CSV `state=draft`); brány Etsy
  API fail-closed (SKU povinné, whitelist polí bez `state`, chybějící
  DB při skladu/registru blokuje, brána i pro uploady, decide jen
  autorita majitele z GUI a atomicky); MCP `manager_list_experiments`
  opraven, Resources/fetch bez vnořených obálek a test volá každý
  MCP nástroj; úlohy GUI+MCP sdílené přes SQLite (`data/jobs.db`,
  zámek, cancel, heartbeat/timeout, strukturovaný výsledek, retence
  logů, MCP jobs list/get/cancel/log). Testy 440 → 463 passed,
  ruff čistý. Manuálně dál zbývá bod 91 (zneplatnění uniklého klíče).

## v2.8 — obsahové brány a jednotné cesty z auditu (22. 12. 2026, lokálně, bez pushe)

- Body 96–99 a 102–103 z auditu funkcí 22. 12. 2026: licenční brána
  ověřuje obsah evidence (existující proof soubor, povolené hodnoty
  `allowed_use` pro komerční prodej, vazba dokladu na assety
  `covered_assets` v migraci v9) a publikační brána navíc nahrané
  digitální soubory (`listings.files_uploaded`), platnou cenu
  a readiness checklist; retry ne-idempotentních POSTů nevytváří
  duplicitní drafty (po 5xx/síťové chybě dohledání podle SKU/titulku
  nebo jasný nejistý stav, selhaný upload = `needs_completion`,
  incomplete bundle = stop); obnova Etsy tokenů pod mezprocesovým
  zámkem s tmp souborem rovnou 0600 a fsync (i v
  `oauth/get_etsy_token.py`, `force` po 401); path traversal
  a Selenium heslo jen na `*.etsy.com`, screenshoty chyb s retencí
  a mimo cloud export; jednotné cesty skladu/fronty pro GUI i MCP
  bez restartu, MCP import jako GUI s migrací a povolenými kořeny,
  čtecí nástroje bez DB nic nezakládají; MCP aktivace stejnou cestou
  jako GUI a dry-run draftu/aktivace jako plná předkontrola
  s blokery (dry-run mají jen živé Etsy nástroje). Existující
  licenční evidence bez existujícího proof souboru, kanonického
  `allowed_use` nebo vazby na assety bude do doplnění publikaci
  blokovat. Testy 463 → 496 passed, ruff čistý.

## v2.11 — oprava auditu závislostí a uzavření bodů 91/92/109/111/112 (22. 12. 2026, lokálně, bez pushe)

- CI po ručním přidání `ci.yml` majitelem (9ec6dea) selhalo jen
  v pip-auditu: pillow 10.1.0 (68 CVE, fix 13.0.0) a fastmcp
  2.14.7 (PYSEC-2026-2475/2476, fix 3.2.0). Závislosti zvednuté na
  `pillow>=13,<14` a `fastmcp>=3.2,<4`; kód MCP serveru je
  s FastMCP 3 kompatibilní bez úprav a všechny brány/scopes
  zachované (586 testů passed). Pillow 13 vyžaduje Python >= 3.11
  a 3.10 je EOL, takže minimální Python je nově 3.11 (CI matice
  3.11/3.12 v lokálním `ci.yml` k ručnímu přidání majitelem).
  Jediné zbývající CVE-2026-137940 (Pillow ImageMath, bez vydané
  opravy, ImageMath se nepoužívá) má cílenou výjimku v CI auditu.
- Majitel smazal uniklý klíč geminigen.ai (bod 91) a živě se
  ověřilo propojení Muse přes Tailscale Serve :8443 s write
  klíčem: health ok (scope write, 51 nástrojů), list-tools přesně
  R+W+X, D nástroj neviditelný i odmítnutý při přímém volání
  (body 111 a 112). DB na notebooku je zatím schéma v8, migrace
  v9 proběhne při importu/startu.

## v2.10 — bezpečnost MCP a vystavení pro Muse (22. 12. 2026, lokálně, bez pushe)

- Body 110 a 111 (rozpracováno) z auditu funkcí 22. 12. 2026:
  scopes R/W/X/D s risk třídou u všech 52 nástrojů a klíči
  MCP_READ_KEY/WRITE_KEY/ADMIN_KEY (legacy MCP_API_TOKEN = write,
  nikdy admin), tools/list filtruje podle scope, anotace
  destructive/idempotent/openWorld pravdivé; fail-closed
  autentizace (bez klíče 503, neautentizovaný režim jen výslovně +
  loopback), Host/Origin allowlist, rate limit, limit těla,
  /docs a /openapi.json jen pro admin klíč; dvoufázové
  confirm_token (5 minut, jednorázové, vázané na nástroj, argumenty
  a scope) pro mazání a živé Etsy akce, idempotency_key a dry_run
  na zápisech; strukturovaný audit JSONL fail-closed u W/X/D
  s čtecím nástrojem etsybrowser_audit_list; brány publikace/mazání
  nejdou vypnout env proměnnou. Vystavení: deploy/muse-setup.sh
  (klíče do .env bez zobrazení, idempotentní, --dry-run/--rotate-keys,
  Tailscale Serve jen /mcp na samostatném HTTPS portu se zachováním
  konfigurace Inzerty, nikdy Funnel), systemd user unity GUI+MCP
  s restartem po pádu, nástroj etsybrowser_health, katalog
  docs/mcp-tool-catalog.json a návod docs/muse-ovladani-navod.md.
  Bod 111 zůstává rozpracovaný do manuálního spuštění setupu
  majitelem na notebooku a ověření Serve/služeb naživo.
  Testy 565 → 586 passed, ruff čistý.

## v2.9 — diagnostika, datová odolnost a limity z auditu (22. 12. 2026, lokálně, bez pushe)

- Body 104–108 a 109 (rozpracováno) z auditu funkcí 22. 12. 2026:
  `gui_diagnostics` je přes MCP výchozí offline a síťové kontroly jsou
  jen negenerující GET (Pollinations balance místo generování),
  monitoring hlídá i OPENROUTER_API_KEY, ETSY_SHARED_SECRET,
  ETSY_SHOP_ID a stáří/verify cloud exportu; zaznamenané selektory
  Selector Recorderu uploader skutečně používá před vestavěnými
  (publish selektor nikdy, Selenium jen draft); GUI serverově
  vynucuje podmínky UI (publish/aktivace/bulk vč. limitu 20 položek,
  potvrzení a předkontroly vazeb) a drobné nekonzistence jsou
  opravené vč. přepínače `mcp_health`; restore DB jen při zastavené
  aplikaci bez wal/shm, cloud export bez symlinků s rozšířeným
  denylistem, streamováním, volitelným šifrováním heslem a verify
  s limity dekomprese, atomické JSON zápisy všude, WAL v manager DB
  a pending-sync reconciliace po selhání evidence; limity rozměrů
  a odpovědi Pollinations, mrtvý legacy kód pryč, uploader validuje
  před každým uploadem s evidencí zpracovaných řádků a
  `driver.quit` ve finally, CSV formula injection escapovaná;
  konfigurace/závislosti/dokumentace sladěné s kódem (pandas pryč,
  pydantic a cryptography deklarované, dev závislosti oddělené,
  horní meze), CI (timeout, concurrency, matice 3.10/3.12,
  pip-audit, secret-scan) připravené v lokálním `ci.yml` k ručnímu
  přidání majitelem spolu s bodem 92. Testy 496 → 565 passed,
  ruff čistý.

## v2.12 — MCP nástroje pro všechny funkce, body 113–116 (22. 12. 2026, lokálně, bez pushe)

- 108 nových MCP nástrojů (celkem 160: R74/W63/X16/D7) ve čtyřech
  modulech `mcp_server/tools_production.py` (výroba: výzkum trhu,
  generování bundle/variants/solo/list/topics jako úlohy, fronta
  obrázků vč. náhledů/ořezů/pořadí/archivace/mazání D, prompty
  a témata CRUD), `tools_products.py` (úprava/smazání produktu,
  bulk ZIP i draft přes brány, export CSV, delivery URL, odstranění
  neověřené vazby D, archivní ZIP, media náhledy, health skladu,
  mockup render/uložení z explicitního zdroje bez globálního stavu,
  editor šablon CRUD), `tools_manager.py` (CRUD příležitostí/
  klíčových slov/nik/idejí vč. skórování, experimenty/kampaně/obsah,
  náklady/sazby/návrh ceny, import objednávek a návštěvnosti,
  checklisty, licenční evidence založení i ověření, lokalizace,
  verze a vazby listingů, ověření záloh, obnova DB D dvoufázově,
  pending-sync) a `tools_etsy.py` (update listingu vč. živé ceny jen
  přes schválení price_change a licenční evidenci, deaktivace,
  listing files, taxonomie, test připojení, nastavení maskovaně
  a zápis jen netajných voleb, CSV nástroje, migrace jako úloha,
  dashboard, print sizes, fallback log, Selenium uploader X jen
  draft). Každý zápis má dry_run + idempotency_key, D a živé Etsy
  zápisy dvoufázové confirm_token, audit fail-closed.
- Tabulka pokrytí `docs/mcp-pokryti-gui.md`: 76 řádků GUI rout
  → nástroj nebo zdůvodněná výjimka (rozhodování schválení, OAuth,
  tajné hodnoty, Selector Recorder, schválení lokalizace, statické
  soubory). Katalog `docs/mcp-tool-catalog.json` přegenerován.
- Rozhodnutí: neevidovaný/neověřený listing se přes MCP vůbec
  nemění (fail-closed přísněji než backend), analytika přijímá
  records/csv_text místo cesty, licenční evidence vyžaduje
  existující proof v povolených kořenech už při zápisu, mockup
  upload zdroje jen v paměti.

## v2.14 — baseline, retrospektiva a health GUI portu (22. 12. 2026)

- `etsybrowser_health` ověřuje identitu GUI odpovědi (titulek/
  značka EtsyBrowser), ne jen TCP odpověď portu; skutečný port
  GUI se zapisuje při startu do `data/gui-runtime.json` a health
  ho čte před fallback skenem. Cizí služba na 8080 (SearXNG)
  už nedává falešné reachable=true.
- Baseline a inventura katalogu/obchodu k 22. 12. 2026
  (`docs/baseline-a-inventura-2026-12-22.md`, body 1 a 5),
  retrospektiva auditu (`docs/retrospektiva-audit-2026-12-22.md`,
  bod 85) a nové body 120–123. Body 17 a 83 uzavřené s důkazy
  živého běhu a zeleného CI; bod 6 licence dál [~] (0/5).

## v2.13 — přenos souborů, vzdálená aktualizace, příprava akceptace (22. 12. 2026)

- Bod 117: `mcp_server/tools_files.py` — chunk upload
  (`file_upload_begin/chunk/commit/abort`) s karanténou
  `data/mcp-uploads`, SHA-256 celku i chunků, limity velikosti,
  whitelist typů podle cíle (fronta/produkt/importy), denylist
  tajemství, zip-slip a zip-bomb ochrana, bezpečné rozbalení jen
  do importů/produktu; download s offset/limitem a hashem, JPEG
  náhledy s limitem rozlišení/velikosti, seznam souborů povolených
  kořenů. Importní cesty jen povolené kořeny (body 99/102).
- Bod 118: `mcp_server/tools_system.py` —
  `etsybrowser_system_update` X dvoufázově (dry-run aktuální/
  dostupné commity, ff-only pull z origin/main, dirty tree a ne-ff
  odmítnuty, závislosti jen při změně requirements.txt, odložený
  restart služeb etsybrowser-mcp/gui a ověření přes health,
  výsledek v `data/system-update-result.json`,
  `etsybrowser_system_update_status`); žádné parametry příkazu/
  cesty/větve. Dokumentace sladěná: Tailscale Serve + Muse
  primární, Cloudflare jen alternativa s varováním.
- Bod 119 příprava: akceptační scénář jen přes Muse jako
  automatizovaný test s mocky a `docs/akceptace-muse-ovladani.md`
  se záznamem živého běhu; živý běh čeká na push, restart na
  notebooku a schválení majitele, bod proto `[~]`.
- Celkem 169 MCP nástrojů (R78/W67/X17/D7), katalog přegenerován,
  tabulka pokrytí doplněná o přenos souborů a aktualizaci.

## v2.15 — převzetí existujícího listingu do evidence, bod 120 (22. 12. 2026)

- Nový MCP nástroj `manager_listing_adopt` (W, dry-run + idempotence):
  listing načte z Etsy API jen ke čtení a založí externí produkt
  EXT-<id> s ověřenou vazbou; na Etsy nic nemění. Celkem 170
  nástrojů (R78/W68/X17/D7), katalog přegenerován.
- Bod 120 ve vyvoj.md přečíslovaný z duplicitního 110; živé převzetí
  Two Storks at Sunset (4644057214) po pushi a aktualizaci notebooku.

## v2.16 — cloud záloha uzavřená a snapshot návštěvnosti (22. 12. 2026)

- Body 19/76 uzavřené po první ověřené šifrované záloze na Google
  Drive, úspěšném testu obnovy na kopii a potvrzení majitele, že
  týdenní systemd timer je enabled i active.
- Bod 123: migrace v10 a snapshot návštěvnosti z Etsy Stats
  (celek, zdroje, listingy, listing+zdroj a vyhledávací fráze jako
  samostatné dimenze), GUI/MCP import, dashboard a týdenní report
  bez dvojího započtení. Stats nemá CSV export návštěvnosti;
  postup a baseline jsou v `docs/navstevnost-analytika.md`.
- Schválené body přímého generování 124–129 a volitelný bod 130
  pro denní API snapshoty views/favorites zapsané do `vyvoj.md`.
- Oprava nasazení bodu 123: MCP zápisy do řídicí vrstvy předem
  aplikují čekající migrace schématu jako GUI, takže import
  návštěvnosti funguje i na databázi, která po aktualizaci kódu
  zůstala ve schématu v9.
- Bod 123 uzavřený po živém importu baseline ze Stats: 39 řádků,
  opakovaný import bez duplicit, dashboard i report ověřené proti
  Stats pro last 30 days a all time.

## v2.17 — registr modelů a Cloudflare klient, bod 124 (22. 12. 2026)

- Verzovaný allowlist `automation/model_registry.py`: jediný povolený
  komerční model je `@cf/black-forest-labs/flux-2-klein-4b`
  (Apache 2.0, pevně 4 kroky, licence/podmínky a datum ověření
  v registru). Aliasy, FLUX.2 [dev], nekomerční klein 9B i neuvedené
  modely se odmítnou před síťovým voláním.
- Klient `automation/cloudflare_ai.py`: multipart REST, přesný prompt
  bez tichých doplňků, seed/guidance, streamovaný limit odpovědi,
  ověření obrázku, metadata se SHA-256 a odhadem neuronů bez
  tajemství, sanitizace chyb a retry jen u bezpečných chyb.
  Vyčerpaná kvóta a read timeout se neopakují.
- Offline mock testy v `tests/test_cloudflare_ai.py`; žádný živý test
  v CI. GUI/MCP kandidáti, evidence a kvótový ledger následují
  v bodech 125–128. Postup nastavení tokenu a limity:
  `docs/prime-generovani-cloudflare.md`.

## v2.18 — evidence generování a licenční brána, bod 125 (22. 12. 2026)

- Migrace v11: `generation_runs`, `generation_candidates`,
  `products.evidence_profile`, `product_files.sha256` a rozšíření
  `licenses_assets` o druh assetu, kryté SHA-256, URL/datum ověření,
  idempotentní klíč a vazbu na běh/kandidáta.
- `manager/generation_evidence.py`: zápis kandidáta ověřený proti
  registru bodu 124 a souboru, kontroly motivu, výběr/zamítnutí
  majitelem, font/upscaler/mockup evidence, atomický export
  `03_Metadata/provenance.json` a automatické `generated_image`
  licenční záznamy kryjící hashe finálních souborů.
- Brána publikovatelného draftu i publikace pro přímé generování
  vyžaduje úplný původ, výběr majitele, pass kontroly, provenance,
  kryté hashe a AI disclosure; vynucuje se v MCP předkontrole,
  Etsy API create/upload cestě i publikační bráně. Legacy explicitní
  draft se nemění.
- Šest nových MCP nástrojů evidence generování (celkem 179,
  R80/W74/X18/D7; write klíč vidí 172), katalog přegenerován.
  Detail: `docs/evidence-generovani.md`.

## v2.19 — kandidáti a lidský výběr, bod 126 (22. 12. 2026)

- Migrace v12: `generation_batches`, pozice běhu/kandidáta v dávce,
  kdo/kdy zapsal kontroly, čas rozhodnutí majitele a čas/důvod
  retenčního smazání souboru.
- GUI `/manager/candidates`: založení dávky, filtry, kontaktní list
  a miniatury, kontroly značek/postav/textu/podobnosti,
  výběr/zamítnutí majitele s důvodem a požadovanými úpravami,
  retenční náhled a potvrzený úklid.
- Kontaktní list JPEG se ukládá do
  `03_Metadata/contact-sheets/`; chybějící/smazaný/hashově změněný
  soubor je placeholder. Provenance obsahuje dávky i retenční
  evidenci smazaných kandidátů.
- Retence výchozí 14 dní: čekající kandidáti se před výběrem
  majitele nemažou, vybraní nikdy; mažou se jen způsobilé
  nevybrané soubory v povolených kořenech se shodným SHA-256.
  Metadata a hashe zůstávají.
- Jedenáct nových MCP nástrojů dávek/kandidátů/kontaktního listu/
  retence (celkem 190, R86/W79/X18/D7; write klíč vidí 183),
  katalog přegenerován. Retenční úklid je dvoufázový a vyžaduje
  výslovné potvrzení majitele.

## v2.20 — lokální kompozice a tisk, bod 127 (22. 12. 2026)

- `manager/composition.py`: z vybraného kandidáta vyrobí master
  (výchozí nejdelší strana 5400 px), prodejní tiskové velikosti JPEG
  sRGB 300 DPI, deterministický delivery ZIP, hlavní/detailní
  náhled a vlastní syntetické mockupy nebo evidované externí
  šablony. Text se sází jen fontem z registru
  `data/font_registry.json` s dokladem licence a SHA-256.
- Real-ESRGAN se použije jen s existující binárkou, oběma soubory
  modelu a očekávanými SHA-256 v `config.json`; jinak kompozice
  použije poctivě označený Lanczos fallback a režim `realesrgan`
  neověřený upscaler odmítne. Diagnostika umí benchmark ověřeného
  Real-ESRGANu.
- Výstupy se registrují do `product_files`; font/upscaler evidence
  kryje hashe finálních souborů, mockup evidence hashe
  marketingových souborů a provenance kryje obě sady. Změna souboru
  po evidenci bránu znovu zavře.
- GUI `/manager/candidates` má registr fontů, diagnostiku upscaleru
  a formuláře kompozice/mockupů. Pět nových MCP nástrojů (celkem
  195, R88/W82/X18/D7; write klíč vidí 188), katalog přegenerován.
  Detail: `docs/lokalni-kompozice-tisk.md`.

## v2.21 — Cloudflare kvóta a diagnostika, bod 128 (22. 12. 2026)

- Migrace v13: `generation_quota_ledger` a
  `generation_runs.quota_ledger_id`. Denní UTC ledger atomicky
  rezervuje celý odhad před sítí proti internímu stropu
  8 000 neuronů (Workers Free 10 000); nad strop se klient ani
  nevytvoří a generování se nespustí.
- Maskované GUI pole Cloudflare Account ID/tokenu v Nastavení,
  netajné volby stropu/timeoutu/pokusů v `config.json` i MCP
  whitelistu. Tajemství přes MCP nelze číst ani zapisovat a
  diagnostika ukazuje jen nastaveno/nenastaveno.
- GUI `/manager/candidates` má kartu kvóty, lokální diagnostiky a
  odhadu; `generation_estimate` vrací sekci `cloudflare`.
- Hlídané živé generování kandidátů dávky jako MCP job ukládá
  soubory do `00_Candidates/batch-<id>/`, eviduje původ a účtuje
  částečné/nejisté chyby konzervativně. Dvoufázové potvrzení a
  souhlas majitele s odhadem jsou povinné.
- Čtyři nové MCP nástroje (celkem 199, R91/W82/X19/D7; write klíč
  vidí 192), katalog přegenerován. Detail:
  `docs/cloudflare-kvota-diagnostika.md`.

## v2.22 — pilotní bundle a akceptace, body 119/122/129 (24. 12. 2026)

- Pilot `SP-261223-01-B` JapandiBotanicalTrio prošel celým tokem
  jen přes Muse/MCP s výjimkami majitele: schválené téma a prompty,
  18 Cloudflare kandidátů za 4 395,96 neuronu, delegovaný výběr
  E2/M1/F4, lokální kompozice a 12 mockupů, delivery ZIP na Drive,
  licence complete 10/10 s krytými hashi a AI disclosure.
- Real-ESRGAN na plné velikosti dal poškozené výstupy a timeout;
  finální postery proto vznikly poctivě evidovaným Lanczosem a
  prošly vizuální QC. Ověřené hashe modelu samy o sobě nestačí.
- Po schválení č. 3 v GUI vznikl nepublikovaný Etsy draft
  4647407078 za 7,90 EUR; sync 7/7 matched bez remote-only a
  neověřených vazeb, sklad 7/7 zdravý. Analytika/report a DB i
  cloud záloha ověřené. Publikace zůstává samostatné rozhodnutí.
- Záznam: `docs/akceptace-muse-ovladani.md`.

## v2.23 — QC, seed poplatků, API snapshoty a listing health, body 131–134 (24. 12. 2026, lokálně)

- QC brána po upscale kontroluje rozměry, téměř černý/bílý/prázdný
  obraz, extrémní ztrátu barevné variance, podezřelé dlaždicování a
  hrubou barevnou odchylku proti zdroji. V auto režimu QC
  selhání/timeout/chyba Real-ESRGANu fallbackuje na poctivě
  evidovaný Lanczos; explicitní Real-ESRGAN selhání odmítne. QC
  metriky jsou v composition JSON/provenance, GUI i MCP odpovědi.
- Seed potvrzených CZ/EUR sazeb majitele z 12. 12. 2026 je
  idempotentní MCP W nástroj s dry-runem, idempotency, auditem a
  konfliktem bez přepsání ruční sazby; GUI náhled/tlačítko je na
  `/manager/health`. Živá DB se zatím neměnila.
- Migrace v14 a denní API snapshoty aktivních listingů
  (`views`/`num_favorers`) jsou oddělené od Etsy Stats visits.
  Sběr je MCP X dvoufázově a jen čte Etsy API; seznam/přírůstky jsou
  R, dashboard/GUI je ukazují samostatně a záporný rozdíl čítače je
  reset/neznámý, ne záporný přírůstek.
- Listing health (MCP R + GUI `/manager/health`) read-only hodnotí
  licenci, delivery URL, soubory/obrázky, vazbu/sync, stav, cenu a
  poplatky, návštěvnost/snapshoty a zálohu a navrhuje prioritizované
  další kroky bez automatických změn.
- Pět nových MCP nástrojů (celkem 204, R94/W83/X20/D7; write klíč
  má po nasazení vidět 197), katalog a allowlist aktualizované.
  Detail: `docs/qc-poplatky-snapshoty-health.md`. Čeká schválení
  pushe, nasazení a živé ověření.

## v2.24 — nasazení a živé ověření bodů 131–134 (24. 12. 2026)

- Dávka byla po schválení majitele pushnuta do `main` commitem
  `314fc54` (40 souborů) a vzdáleně nasazena na notebook; health
  potvrdilo commit `314fc54d9556`, DB schéma v14 s integritou OK,
  GUI 8080 a 197 nástrojů pro write scope.
- Živý seed vložil 5 potvrzených CZ/EUR sazeb bez konfliktu.
  Kalkulace pro 7,90 EUR při ilustrativním kurzu USD 0,90 dala
  poplatky 1,59 EUR a čistý příspěvek 6,31 EUR.
- První read-only API snapshot uložil 6 aktivních listingů bez chyb
  (Japandi a Winter Botanical views/favorites 0/0, Two Storks 3/0,
  Dramatic Seascape 3/0, Dunrobin 53/0, Prague Castle 35/0);
  přírůstky jsou do druhého srovnatelného dne správně prázdné.
- Listing health živě vrátil 11 produktů, poplatky i zálohu OK a
  49 prioritizovaných dalších akcí bez automatických změn.

## Pravidla dalšího verzování

- Nová verze = nový záznam nahoře v chronologii níže, staré záznamy se
  nemění. Drobné opravy dokumentace bez změny systému verzi nezvyšují.
- Změna rozhodnutí majitele, architektury, bran, sazeb nebo rozsahu
  sortimentu vždy znamená nový záznam s datem a odkazem na důkaz.


## 25. 12. 2026 — Body 135–142 autonomie a provoz

- DB migrace v15: autonomní politika/audit/kill switch, pipeline,
  Drive delivery, scheduler/watchdog, objednávky/recenze, experimenty,
  FX a listing media operace.
- 42 nových MCP nástrojů; celkem 246 (R116/W92/X31/D7), write scope
  239. Aktivace politiky, zvýšení limitů a release kill switche jsou
  jen majitel v GUI `/manager/autonomy` (96 GUI rout).
- Výchozí politika i scheduler úlohy jsou vypnuté; externí akce
  vyžadují dry-run + confirm token + allow aktivní politiky.
- Nový souhrn `docs/autonomie-a-provoz.md`; aktualizované README,
  manual, MCP pokrytí/katalog, datový slovník, runbook a vyvoj.
- Pushnuto commity 1e510f9 a 6b948dc a nasazeno na notebook;
  health DB v15 integrita OK, GUI 8080, write scope 239 nástrojů,
  politika bez aktivní verze a 6 scheduler úloh vypnutých.
- Živě ověřeno: tesseract 5.3.4, ECB kurz USD/EUR, shop sections
  (0) a inventory Japandi (999 ks, 7,90 EUR).
- Živě ověřeno 25. 12. 2026: Drive delivery upload Japandi ZIPu
  (size/hash/link), anyone-reader odkaz i revoke; původní delivery
  URL obnovena. Po OAuth reautorizaci se scope transactions_r
  staženy 3 receipts, 3 transakce a 1 recenze bez chyb.

## 26. 12. 2026 — Bod 143 šablony editoru mockupů při vytváření

- Kompozice i mockupy z masteru umí vybrat šablonu uloženou
  v editoru mockupů jménem (`stored_mockup_templates`); rám se bere
  z `data/mockup_templates.json`, v GUI kandidátů jsou šablony jako
  zaškrtávátka.
- Nový registr licenční evidence
  `data/mockup_template_licenses.json` (zdroj/autor/licence/doklad/
  povolené použití/SHA-256); `mockup_templates` a
  `mockup_template_get` hlásí stav licence, použitelnost a blockery,
  `mockup_template_save` i GUI editor umí evidenci uložit.
- Šablona bez doloženého původu/licence se při vytváření
  fail-closed odmítne; starých 13 šablon tak čeká na doložení
  majitelem. Počet MCP nástrojů se nemění (246, write scope 239),
  GUI má 97 rout.

## 26. 12. 2026 — Bod 144 Gemini Deep Research jako ruční zdroj rešerší

- Nový `manager/gemini_research.py`: šablony zadání pro trendy,
  konkurenci a SEO/niche otázky wall-artu pro evropský trh (povinné
  citace s URL a datum) a import hotové zprávy do `research_runs`
  se `source='gemini_deep_research'` bez migrace schématu; text,
  URL zdrojů a metadata v `parameters` JSON, idempotence přes
  SHA-256 obsahu, zpráva bez zdrojů se jen označí.
- GUI `/manager/research`: generátor zadání ke zkopírování, import
  vloženého textu/Markdownu nebo `.md`/`.txt` exportu z Google Docs
  a seznam uložených rešerší (99 GUI rout).
- Tři MCP nástroje `manager_gemini_research_prompt` (R),
  `manager_gemini_research_import` (W, dry-run) a
  `manager_gemini_research_list` (R); celkem 249 nástrojů
  (R118/W93/X31/D7), write scope 242, katalog a pokrytí GUI
  aktualizované.
- Žádné API, API klíč ani automatizace prohlížeče: běh Deep
  Research dělá majitel ručně na free účtu (rozpočet 0 €). Návod
  pro začátečníka, limity free plánu a soukromí:
  `docs/gemini-deep-research.md`.

## 26. 12. 2026 — Uzavření bodů 143 a 144

- Bod 143 uzavřen: commit `c3e2758` nasazený na notebooku (součást
  špičky `6b75a47`, GUI 8080, DB v15), majitel prohlásil vlastní
  původ všech 13 šablon, licence zaregistrovaná a živě ověřeno
  13/13 `usable_for_creation`. Kanonické obálky `x/y/w/h`
  z editoru u `sablona_byt_2`, `sablona_byt_4` a
  `sablona_luxus_1` zapsány do `data/mockup_templates.json`
  v mainu, aby lokální normalizace neblokovala aktualizace.
- Bod 144 uzavřen: commit `c373b9c` nasazený spolu s auditními
  commity ETS-01–04 (notebook na `6b75a47`, 242 write nástrojů),
  prompt/list i import dry-run živě ověřené a první ruční rešerše
  majitele z Gemini Deep Research uložená přes GUI
  (`research_run_id` 4, 44 811 znaků, 49 zdrojových URL).
