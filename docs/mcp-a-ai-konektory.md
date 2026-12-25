# MCP a AI konektory (MCP-6)

Jak napojit AI klienty (ChatGPT, Mistral Le Chat, Perplexity, Muse.AI,
Gemini) na lokální řídicí vrstvu EtsyBrowseru přes hybridní MCP + OpenAPI
server (MCP-2).

## Co server umí

- **Port 8765** (odděleně od GUI na 8080). Startuje se s GUI (`bash start.sh`)
  nebo ručně: `python -m mcp_server.server` (HTTP) resp. `python -m mcp_server`
  (stdio pro lokální CLI klienty, např. Claude Desktop, Codex).
- **Endpointy:**
  - `/mcp` — MCP Streamable HTTP (stateless), pro AI klienty s MCP podporou,
  - `/api/v1/<nástroj>` — REST volání téhož jako MCP nástroje, popis v `/openapi.json`,
  - `/health` — stav bez autentizace (hlídá ho `gui/watchdog.py`, opt-in `mcp_health: true` v config.json).
- **Nástroje** (plný katalog přes nástroj `search` nebo `etsybrowser://tools/catalog`):
  čtení (přehledy, příležitosti, analytika, monitoring, diagnostika, produkty),
  výroba a příprava (import, kalkulace, zálohy, SEO/obrázky jako úlohy),
  zápisy s branami (draft, aktivace, změna ceny, mazání). Body 113–116
  přidaly nástroje výroby (výzkum, generování, fronta, prompty/témata),
  produktů a mockupů (úprava, bulk, delivery URL, editor šablon, render
  z explicitního zdroje), manager zápisů (CRUD příležitostí/idejí/
  experimentů/kampaní/obsahu, náklady, analytika, checklisty, licenční
  evidence, lokalizace, verze a vazby listingů, ověření záloh, obnova
  DB) a živého Etsy/ostatních (update/deaktivace listingu, taxonomie,
  nastavení netajných voleb, CSV, migrace, dashboard, Selenium uploader
  jen draft). Bod 117 přidal přenos souborů (`file_list`,
  `file_download` s offset/limitem a SHA-256, `file_preview` jako
  JPEG náhled, chunk upload `file_upload_begin/chunk/commit/abort`
  s karanténou, hashem a whitelistem cílů fronta/produkt/importy;
  tajemství se nikdy nepřenášejí). Bod 118 přidal vzdálenou
  aktualizaci `etsybrowser_system_update` (X dvoufázově, ff-only,
  dirty tree odmítnut, restart služeb a ověření přes health;
  stav `etsybrowser_system_update_status`). Tabulka pokrytí GUI rout je v `docs/mcp-pokryti-gui.md`;
  výjimky majitele: rozhodování schválení, OAuth, tajné hodnoty,
  Selector Recorder (interaktivní), schválení lokalizace. Živé Etsy
  nástroje a destruktivní akce mají dvoufázové potvrzení (dry-run s blokery
  vydá jednorázový `confirm_token`); ostatní zápisy mají volitelný
  `dry_run` a `idempotency_key`. Katalog všech 246 nástrojů (R116/W92/X31/D7; write scope 239) s risk
  třídami R/W/X/D je v `docs/mcp-tool-catalog.json`.
- **Povinné nástroje pro ChatGPT Deep Research:** `search` (prohledá katalog
  produktů, výzkumy a nástroje) a `fetch_resource` (načte produkt, výzkum,
  pravidla, katalog nástrojů).
- **MCP Resources:** `etsybrowser://rules/pravidla` (protokol pojmenování
  SKU), `etsybrowser://products/catalog`, `etsybrowser://jobs/history`,
  `etsybrowser://analytics/overview`.

## Bezpečnost (přečtěte před vystavením ven)

1. **Scopes R/W/X/D a klíče** (bod 110) — v `.env`:
   `MCP_READ_KEY` (R čtení), `MCP_WRITE_KEY` (R+W+X, běžná práce AI),
   `MCP_ADMIN_KEY` (R+W+X+D vč. destruktivních, jen na přání majitele).
   Legacy `MCP_API_TOKEN` funguje jako write klíč, nikdy admin.
   Klíče generuje `deploy/muse-setup.sh`, nikdy se neposílají v chatu.
   **Bez klíče server vrací 503** (fail-closed); neautentizovaný režim
   jen výslovně `MCP_ALLOW_UNAUTHENTICATED_LOCAL=1` + loopback bind.
   `tools/list` filtruje podle scope, D nástroj s write klíčem není
   vidět ani volatelný, `/docs` a `/openapi.json` vyžadují admin klíč.
   Host/Origin allowlist (loopback + `MCP_ALLOWED_HOSTS`), rate limit
   a limit těla požadavku jsou vynucené middleware.
2. **Schvalovací brány** — publikace, změna ceny a mazání bez schválení
   majitele neprojdou a **nejdou vypnout env proměnnou**
   (`MCP_REQUIRE_APPROVAL_FOR_PUBLISH=false` nemá účinek). Rozhoduje
   jen majitel v GUI (`/manager` → Schválení); AI přes MCP může jen
   žádat (`manager_request_approval`) a provádět už schválené akce.
   Živé Etsy akce a mazání navíc vyžadují dvoufázové potvrzení
   (`confirm_token` z dry-runu, 5 minut, jednorázový, vázaný na
   argumenty a scope).
3. **Žádná tajemství** — server nikdy nevrací klíče ani tokeny; health
   a diagnostika hlásí jen ano/ne. Audit každého volání je strukturovaný
   v `data/mcp_audit.jsonl` (čtení nástrojem `etsybrowser_audit_list`)
   a záznam v `change_log`; zápis bez auditu se neprovede (fail-closed).
4. **Lokalita a vystavení** — server naslouchá na `MCP_SERVER_HOST=127.0.0.1`.
   Pro Muse se ven vystavuje **jen cesta `/mcp` přes Tailscale Serve**
   na samostatném HTTPS portu (bod 111, `deploy/muse-setup.sh`,
   návod `docs/muse-ovladani-navod.md`); GUI, REST, `/docs` i `/health`
   zůstávají lokální. Nikdy Tailscale Funnel.

## Lokální napojení (bez tunelu)

- **Claude Desktop / Codex / jiné CLI (stdio):** přidejte MCP server s
  příkazem `python -m mcp_server` (pracovní adresář = root repozitáře).
- **OpenAPI klienti:** načtěte `http://127.0.0.1:8765/openapi.json`; volání
  `POST /api/v1/<nástroj>` s hlavičkou `Authorization: Bearer <token>` a
  tělem `{"arguments": {...}}`.
- **MCP klienti s HTTP:** URL `http://127.0.0.1:8765/mcp`, stejný Bearer token.

## Vzdálené napojení přes Tailscale Serve (doporučeno, bod 111)

`bash deploy/muse-setup.sh` vygeneruje klíče do `.env`, nainstaluje
systemd user služby GUI+MCP a nastaví Tailscale Serve jen na cestu
`/mcp` (samostatný HTTPS port, výchozí 8443; stávající Serve
konfigurace Inzerty na stejném MagicDNS hostu se zachová). Postup
krok za krokem pro majitele: `docs/muse-ovladani-navod.md`.

## Vzdálené napojení přes Cloudflare Tunnel (alternativa)

**Varování:** veřejný tunel je pro Muse nevhodný a zbytečný
(notebook je v tailnetu, primární cesta je Tailscale Serve výše).
Ponechán jen jako alternativa pro jiné klienty, kteří do tailnetu
nemohou: vystavuje server na veřejnou URL, takže silný klíč podle
scope a Cloudflare Access jsou povinné a tunel se má vypnout, jakmile
není potřeba. Nikdy přes něj nepoužívat admin klíč.

1. Nainstalujte `cloudflared` (https://developers.cloudflare.com/cloudflare-one/connections/connect-networks/downloads/).
2. Rychlý dočasný tunel (URL se změní po restartu):
   ```bash
   cloudflared tunnel --url http://127.0.0.1:8765
   ```
   Vypíše veřejnou `https://<náhodná>.trycloudflare.com` adresu.
3. Stálý tunel s vlastní doménou (doporučeno):
   ```bash
   cloudflared tunnel login
   cloudflared tunnel create etsybrowser
   cloudflared tunnel route dns etsybrowser mcp.vase-domena.cz
   cloudflared tunnel run etsybrowser
   ```
   (config.yml s ingress na `http://127.0.0.1:8765`.)
4. **Volitelně Cloudflare Access** — před server postavíte přihlašování
   (e-mail/SSO); token z `.env` i tak zůstává povinný.
5. Bezpečnostní pořadí: Cloudflare Access → Cloudflare (TLS) → bearer token
   → schvalovací brány. Token nikdy nekommunikujte v URL, jen v hlavičce.

## Postup napojení podle klienta

| Klient | Cesta | Poznámky |
|---|---|---|
| ChatGPT (Plus/Pro) | Nastavení → Connectors → MCP, URL `https://…/mcp` | Deep Research použije `search`/`fetch_resource`; zápisové nástroje projdou jen přes brány |
| Mistral Le Chat | Připojit konektor MCP s URL a hlavičkou `Authorization` | REST alternativně přes `/openapi.json` |
| Perplexity | MCP konektor (kde je dostupný) nebo OpenAPI | volání jen čtecích nástrojů doporučeno |
| Muse.AI | MCP i OpenAPI podle podpory klienta | stejné endpointy |
| Gemini | MCP přes podporované rozhraní (OpenAPI jako fallback) | JSON výstupy jsou kompatibilní |

U všech klientů: vyplňte URL + hlavičku `Authorization: Bearer <klíč podle scope>`.
Po napojení spusťte nástroj `search` s dotazem „produkty“ a `fetch_resource`
na `etsybrowser://rules/pravidla` — když vrátí katalog, je spojení funkční.

## Přenositelný SKILL.md

`mcp_server/SKILL.md` je stručný návod pro AI agenta (přenositelný mezi
klienty): jak server najít, jak volat nástroje, čeho se držet (brány,
neznámá data, žádná publikace bez schválení).

## Související

- Bezpečnostní základ a servisní vrstva: `mcp_server/service_layer.py` (MCP-1),
- server: `mcp_server/server.py` (MCP-2), `search`/`fetch` a resources (MCP-3),
- výrobní nástroje (MCP-4) a zápisy s branami (MCP-5).
- Změny dokumentu systému: `docs/changelog-systemu.md`.
