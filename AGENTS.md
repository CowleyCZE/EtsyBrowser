# AGENTS.md — EtsyBrowser

Mapa modulů: `docs/mapa-modulu.md`. Rozhodnutí o uzavřeném PR #2:
`docs/rozhodnuti-pr2.md`. Podrobnosti v README a `docs/`.

## Spuštění

```bash
bash start.sh            # GUI (127.0.0.1:8080) + MCP server (8765); vytvoří .venv a nainstaluje závislosti
pip install -r requirements.txt
python -m gui            # jen GUI
python -m mcp_server.server   # MCP/OpenAPI server (HTTP, port 8765)
python -m mcp_server          # MCP stdio pro lokální CLI klienty
```

## Testy a ověření (offline)

```bash
python -m pytest tests
ruff check . --select E9,F63,F7,F82
```

Testy nesmí volat živé Etsy/Groq/Pollinations/Cloudflare API;
`tests/conftest.py` blokuje síť. Strategie: `docs/testovaci-strategie.md`.

## Bezpečnostní pravidla

- Tajemství patří jen do `.env` / `config.json` (nikdy do gitu, logů ani
  odpovědí); vzor je `.env.example`. Klíče se neposílají do prohlížeče.
- Živé akce na Etsy (publikace, změna ceny, mazání, odesílání kupujícím)
  jen po potvrzení majitele přes schvalovací brány; brány nejdou vypnout
  env proměnnou. Autonomie je výchozí vypnutá a aktivuje ji jen majitel
  v GUI `/manager/autonomy`.
- Hlavní cesta na Etsy je oficiální API; Selenium (`src/uploader.py`) je jen
  omezený fallback bez stealth chování a každé použití se loguje
  (`docs/audit-api-vs-selenium.md`).
- Osobní údaje kupujících se neukládají (maskování v `manager/orders.py`);
  navržené odpovědi se nikdy automaticky neodesílají.
- Chybějící data se nevymýšlejí: neznámá hodnota zůstává neznámá
  (`None`), blokery se hlásí majiteli.

## MCP/OpenAPI server (mcp_server/, port 8765)

Hybridní server pro AI klienty (FastMCP `>=3.2,<4` dle requirements.txt): `/mcp` (Streamable HTTP), `/api/v1/*` REST
s `/openapi.json`, `/health`. Přístup chrání scopes R/W/X/D podle klíčů
`MCP_READ_KEY`/`MCP_WRITE_KEY`/`MCP_ADMIN_KEY` v `.env` (legacy
`MCP_API_TOKEN` = write; bez klíče 503, fail-closed; bod 110);
publikace, změna ceny a mazání procházejí schvalovacími branami, které
nejdou vypnout env proměnnou (rozhoduje jen majitel v GUI). Ven se
vystavuje jen `/mcp` přes Tailscale Serve (`deploy/muse-setup.sh`,
návod `docs/muse-ovladani-navod.md`); katalog nástrojů
`docs/mcp-tool-catalog.json`. Napojení klientů:
`docs/mcp-a-ai-konektory.md`, přenositelný návod pro agenty:
`mcp_server/SKILL.md`. Živé Etsy akce a mazání dvoufázově: nejdřív
`dry_run=True` (předkontrola s blokery + `confirm_token`), živé
provedení jen po schválení majitele; ostatní zápisy mají volitelný
`dry_run` a `idempotency_key`.
Přenos souborů přes MCP (bod 117) jen nástroji `file_*` do povolených
cílů (fronta/produkt/importy) s karanténou a SHA-256; tajemství se
nikdy nepřenášejí. Vzdálená aktualizace (bod 118) jen
`etsybrowser_system_update` dvoufázově a na výslovný pokyn majitele;
akceptační scénář celého ovládání je v
`docs/akceptace-muse-ovladani.md` (bod 119).
