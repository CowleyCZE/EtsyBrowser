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
  zápisy s branami (draft, aktivace, změna ceny, mazání). Dry-run mají
  jen živé Etsy nástroje `start_etsy_draft`, `etsy_activate_listing`
  a `etsy_delete_draft` (výchozí `dry_run=True`; draft/aktivace vrací
  plnou předkontrolu s blokery), ostatní zápisy zapisují rovnou.
- **Povinné nástroje pro ChatGPT Deep Research:** `search` (prohledá katalog
  produktů, výzkumy a nástroje) a `fetch_resource` (načte produkt, výzkum,
  pravidla, katalog nástrojů).
- **MCP Resources:** `etsybrowser://rules/pravidla` (protokol pojmenování
  SKU), `etsybrowser://products/catalog`, `etsybrowser://jobs/history`,
  `etsybrowser://analytics/overview`.

## Bezpečnost (přečtěte před vystavením ven)

1. **Bearer token** — nastavte v `.env`:
   ```
   MCP_API_TOKEN=<dlouhý náhodný token>
   ```
   Bez tokenu server slouží jen na `127.0.0.1` pro lokální testování (varuje do logu).
2. **Schvalovací brány** — `MCP_REQUIRE_APPROVAL_FOR_PUBLISH=true` (výchozí).
   Publikace, změna ceny a mazání bez schválení majitele neprojdou; rozhoduje
   jen majitel v GUI (`/manager` → Schválení). AI přes MCP může jen žádat
   (`manager_request_approval`) a provádět už schválené akce.
3. **Žádná tajemství** — server nikdy nevrací klíče ani tokeny; diagnostika
   hlásí jen ano/ne. Audit každého volání je v `change_log` databáze (actor
   `mcp_server`).
4. **Lokalita** — server nasloučí na `MCP_SERVER_HOST=127.0.0.1`. Ven ho
   vystavujte jen tunelem s tokenem (níže).

## Lokální napojení (bez tunelu)

- **Claude Desktop / Codex / jiné CLI (stdio):** přidejte MCP server s
  příkazem `python -m mcp_server` (pracovní adresář = root repozitáře).
- **OpenAPI klienti:** načtěte `http://127.0.0.1:8765/openapi.json`; volání
  `POST /api/v1/<nástroj>` s hlavičkou `Authorization: Bearer <token>` a
  tělem `{"arguments": {...}}`.
- **MCP klienti s HTTP:** URL `http://127.0.0.1:8765/mcp`, stejný Bearer token.

## Vzdálené napojení přes Cloudflare Tunnel (zdarma)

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

U všech klientů: vyplňte URL tunelu + hlavičku `Authorization: Bearer <MCP_API_TOKEN>`.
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
