# Audit funkcí EtsyBrowseru — 22. 12. 2026

Rozsah: repozitář CowleyCZE/EtsyBrowser, větev main, commit `0f5716a`.
Audit jen pro čtení, žádné živé volání Etsy ani AI služeb, žádné
změny dat majitele. Nové body z nálezů jsou ve vyvoj.md 91–119
(jediný zdroj pravdy; opravy-todo.md na ně odkazuje).

## Metoda a ověření

- Inventura GUI: 75 rout (33 GET, 42 POST) proti 46 MCP nástrojům.
  Plný MCP ekvivalent má 13 rout, částečný 11, bez ekvivalentu 51
  (z toho část záměrně jen majitel: rozhodování schválení, OAuth,
  tajné hodnoty). 20 MCP nástrojů nemá GUI protějšek.
- Inventura jádra: manager/, automation/, src/, oauth/ (35 souborů,
  cca 14,5 tis. řádků). Žádný TODO/FIXME/NotImplemented; žádná
  šablona bez backendu ani formulář bez routy.
- MCP server: hybridní FastMCP Streamable HTTP (`/mcp`) + REST/OpenAPI
  na portu 8765, 46 nástrojů, schvalovací brány, dry-run u draftu,
  aktivace a mazání, audit do change_log, 4 MCP Resources.
- Testy spuštěné při auditu na tomto commitu: **440 passed**,
  `ruff check . --select E9,F63,F7,F82` čistý. Nálezy níže tedy
  testovací sada nekryje; každý nový bod má vlastní ověření.

## Kritické nálezy (body 91–99)

1. Tvrdě zapsaný API klíč geminigen.ai v
   `automation/debug_gemini_curl.py` ve veřejném repu od commitu
   `00440b3`, navíc `verify=False`. Klíč považovat za uniklý
   (hodnota se do tohoto dokumentu nepíše). Body 91, 92.
2. Kalibrační server `run_config_server` poslouchá na 0.0.0.0:8000
   bez autentizace, servíruje soubory z `automation/` a
   `POST /save_config` přepisuje šablony bez validace. Bod 93.
3. Selenium cesta publikuje bez publikační brány
   (`publish_listings=true` kliká Publish; `fill_csv` generuje
   `state=active`). Bod 94.
4. Brány Etsy API jdou obejít vynecháním SKU nebo chybějící
   manager DB (fail-open); schválení majitele je jen řetězec
   `decided_by="owner"` od volajícího. Body 95, 96.
5. Retry ne-idempotentního POST může vytvořit duplicitní draft;
   upload draftu hlásí úspěch i bez obrázků. Bod 97.
6. Souběh obnovy Etsy tokenů bez zámku, práva tmp souboru až po
   zápisu. Bod 98.
7. Path traversal v pomocných funkcích a Selenium heslo psané na
   libovolnou URL z configu bez ověření domény. Bod 99.

## Funkční nálezy (body 100–109)

- MCP nástroj `manager_list_experiments` je vždy rozbitý (chybí
  argument `conn`); MCP Resources a `fetch_resource` vrací vnořené
  obálky místo dat. Bod 100.
- Úlohy GUI (8080) a MCP (8765) běží v oddělených procesech:
  nejsou vidět napříč, historie se přepisuje, běží paralelně místo
  serializace; chybí cancel/log přes MCP. Bod 101.
- MCP ignoruje cesty skladu z config.json a GUI po změně cest
  ukazuje starý sklad do restartu; MCP import bez migrace DB a
  s libovolnými cestami. Bod 102.
- MCP aktivace obchází kontrolu nahraných souborů a neaktualizuje
  metadata; dry-run draftu nehlásí blokery. Bod 103.
- `gui_diagnostics` není read-only/offline, ač to tvrdí a má
  `readOnlyHint=true`; monitoring nevidí nové klíče ani stáří
  cloud zálohy. Bod 104.
- Selector Recorder ukládá selektory, které uploader nepoužívá
  (fake integrace). Bod 105.
- Serverová validace GUI spoléhá na UI; drobné GUI nekonzistence.
  Bod 106.
- Restore DB vs. WAL, cloud export se symlinky a bez šifrování,
  neatomické JSON zápisy, vícekrokové operace bez reconciliace.
  Bod 107.
- Generování bez limitů rozměrů/odpovědi, prompt v URL, mrtvý
  legacy kód; uploader validuje jen v dry-runu, duplicity, únik
  driveru, CSV formula injection. Bod 108.
- `.env.example` a `config.example.json` neúplné, nepoužívaný
  pandas a nedeklarovaný pydantic, CI bez timeoutu/matice/secret
  scanu, dokumentace slibuje Gemini a uvádí jinou verzi fastmcp,
  než se instaluje; statistiky obou todo neseděly a hotové body
  nebyly archivované (opraveno v této dávce). Bod 109.

## Muse a kompletní ovládání (body 110–119)

Dnes Muse EtsyBrowser ovládat nemůže: MCP server existuje, ale
není napojený (žádný Tailscale Serve, connector ani skill na straně
Muse; dokumentace doporučuje veřejný Cloudflare Tunnel) a má jeden
sdílený Bearer token bez scopes, prázdný token znamená server bez
autentizace, chybí Host/Origin validace, dvoufázové potvrzení,
idempotence a audit je fail-open. Pokrytí funkcí je částečné:
chybí většina výroby, zápisy produktů, mockup editor, manager CRUD
vč. licenční evidence, živá úprava listingu, nastavení, CSV,
migrace a přenos souborů.

Cílová architektura podle vzoru Inzerty (body 110–119 po fázích):
bezpečnost serveru (scopes R/W/X/D, fail-closed) → Tailscale Serve
jen na `/mcp` se zachováním Serve konfigurace Inzerty + systemd →
connector `custom.etsybrowser` a skill na straně Muse → doplnění
chybějících nástrojů po oblastech → přenos souborů → vzdálená
aktualizace a dokumentace → akceptační scénář jen přes Muse.
Trvalé výjimky majitele: rozhodování schválení, OAuth přihlášení
a zadávání tajných hodnot.

## Co je v pořádku (ověřeno)

- SQL parametrizované, žádný eval/exec/shell=True/pickle; OAuth
  PKCE S256 se state a callbackem jen na localhost.
- Migrace DB atomické se zálohou; import idempotentní, neověřené
  vazby označuje; publikační a mazací brány v GUI i API vrstvě
  existují a rozhodování schválení správně není v MCP.
- OpenRouter záloha vynucuje modely `:free`; Pollinations 402 je
  tvrdé zastavení bez dobíjení, evidence původu s kanonickým
  modelem.
- GUI interně konzistentní: všechny formuláře míří na existující
  routy, CSRF a localhost ochrana, bezpečné cesty produktů/médií.
- Registr MCP nástrojů konzistentní (46 = 46).
