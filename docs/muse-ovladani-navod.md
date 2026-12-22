# Ovládání EtsyBrowseru přes Muse — návod pro majitele

Bod 111: MCP server EtsyBrowseru běží jako systemd user služba na notebooku
a Muse se k němu připojuje přes Tailscale Serve, jen cestou `/mcp`, na
samostatném HTTPS portu (výchozí 8443). Inzerty na stejném MagicDNS hostu
(https://host/ na portu 443, vlastní `/mcp`) zůstává nedotčená. GUI
(127.0.0.1:8080) se ven nevystavuje nikdy.

## Předpoklady

- Notebook s Linux Mint, repozitář typicky `~/Documents/Github/EtsyBrowser`.
- **Nejdřív `git pull`** v repozitáři, ať máš aktuální `deploy/` a MCP server.
- Tailscale nainstalovaný a přihlášený (`tailscale status` ukáže MagicDNS
  jméno notebooku, např. `cowley-thinkbook-15-g2-itl.tail2e2abc.ts.net`).
  V Tailscale admin konzoli musí být zapnuté MagicDNS a HTTPS Certificates
  (už je, kvůli Inzerty).
- Jednou spuštěné `bash start.sh` (vytvoří `.venv` a nainstaluje závislosti).
  Setup skript pak služby naváže na python z `.venv`; bez něj použije
  systémový python3 a varuje.

## Spuštění setup skriptu

Nejdřív nasucho — `--dry-run` nic nemění, jen vypíše plán a příkazy, které
by spustil:

```bash
cd ~/Documents/Github/EtsyBrowser
bash deploy/muse-setup.sh --dry-run
```

Když plán sedí, spusť ostře:

```bash
bash deploy/muse-setup.sh
```

Skript je idempotentní: opakované spuštění existující klíče ani Serve
konfiguraci nepřepíše, jen doplní, co chybí.

### Co skript udělá

1. **`.env`** v kořeni repa: vytvoří z `.env.example`, pokud chybí, nastaví
   práva `0600` a vygeneruje klíče `MCP_READ_KEY`, `MCP_WRITE_KEY`,
   `MCP_ADMIN_KEY` (kryptograficky, `openssl rand -hex 32`). Existující
   neprázdné klíče nikdy nepřepisuje a hodnoty nikdy nevypisuje — ani na
   obrazovku, ani do logu. Dále nastaví `MCP_SERVER_HOST=127.0.0.1`
   (server poslouchá jen lokálně), `MCP_SERVER_PORT=8765` (pokud není
   nastavený jinak) a doplní `MCP_ALLOWED_HOSTS` o MagicDNS host notebooku
   (bez něj MCP server požadavky přes Serve odmítne jako cizí Host, 403).
2. **systemd user služby** `etsybrowser-gui` a `etsybrowser-mcp`: nainstaluje
   jednotky z `deploy/` do `~/.config/systemd/user/` s dosazenou skutečnou
   cestou repa a pythonem, pak `systemctl --user daemon-reload` a
   `enable --now`. Obě mají `Restart=on-failure` — po pádu samy naběhnou.
   GUI služba má `GUI_NO_BROWSER=1`, takže při startu neotevírá prohlížeč.
3. **Tailscale Serve**: nejdřív přečte stávající konfiguraci
   (`tailscale serve status --json`), takže Inzerty zachová. EtsyBrowser
   vystaví jen cestu `/mcp` na samostatném HTTPS portu:

   ```bash
   tailscale serve --bg --https=8443 --set-path=/mcp http://127.0.0.1:8765/mcp
   ```

   Samostatný port je nutný, protože Inzerty drží 443 včetně vlastní cesty
   `/mcp` — na stejném portu by se cesty srazily. Když je 8443 obsazený
   jinou službou, skript zkusí 8444, 8445, … a zvolený port vypíše. Když už
   EtsyBrowser `/mcp` v Serve je, nic nemění. Skript nikdy nepoužije Funnel
   a nikdy neresetuje Serve konfiguraci (`tailscale serve reset` by smazal
   i Inzerty).

Když tailscale chybí nebo není přihlášený, skript pokračuje jen
s varováním: klíče a služby nastaví, Serve přeskočí a v souhrnu vypíše,
co doplnit ručně. Po přihlášení tailscale stačí setup spustit znovu.

## Ověření

```bash
tailscale serve status
# musí ukazovat Inzerty na 443 (beze změny) + EtsyBrowser /mcp na 8443 navíc

systemctl --user status etsybrowser-mcp etsybrowser-gui
curl -s http://127.0.0.1:8765/health
# {"ok": true, ...} bez tajemství
```

Test restartu po pádu (volitelné): `systemctl --user kill etsybrowser-mcp`
a po pár sekundách znovu `status` — služba má sama naběhnout
(`Restart=on-failure`, `RestartSec=5`).

Pozor na kolizi se `start.sh`: ten spouští GUI i MCP server sám. Když běží
systemd služby, `start.sh` už nepoužívej (GUI by si našlo jiný port, MCP by
se o 8765 pralo se službou a ta by padala). Buď služby, nebo `start.sh`
s `MCP_AUTOSTART=0`.

## Zadání klíče do Muse

1. Hodnotu `MCP_WRITE_KEY` najdeš v `.env` v kořeni repa (setup skript ji
   záměrně nevypisuje).
2. Zadej ji **jen na zabezpečené stránce Muse**, kam tě Muse pošle při
   připojování connectoru `custom.etsybrowser` (bod 112). **Nikdy klíč
   neposílej v chatu**, e-mailem ani do Gitu.
3. Endpoint pro connector: `https://<MagicDNS-host>:8443/mcp`
   (skript přesnou adresu vypíše v souhrnu; port se může lišit, když byl
   8443 obsazený).
4. Pokud máš v Tailscale ACL omezené zařízení Muse jen na port 443
   notebooku (kvůli Inzerty), povol mu i port 8443, jinak se k EtsyBrowseru
   nepřipojí. ACL měň opatrně, ať si neodřízneš vlastní zařízení.

### Scopes R / W / X / D

Klíče určují, co Muse smí:

| Klíč | Scope | Co umí |
|---|---|---|
| `MCP_READ_KEY` | R | jen čtení (health, seznamy, statistiky) |
| `MCP_WRITE_KEY` | R+W+X | běžná práce: zápisy do skladu/manageru (W) a externí akce přes brány (X, např. Etsy draft po schválení) |
| `MCP_ADMIN_KEY` | R+W+X+D | navíc destruktivní akce (D, mazání) — dvoufázově s potvrzením |

Do Muse zadávej běžně **write klíč**. Admin klíč jen na výslovné přání,
když je opravdu potřeba mazat; po akci zvaž návrat na write klíč (rotace
níže, nebo přepojení connectoru). I s admin klíčem platí schvalovací brány:
publikaci, změnu ceny a mazání na Etsy rozhoduješ jen ty v GUI.

## Rotace klíčů

```bash
bash deploy/muse-setup.sh --rotate-keys
```

Vygeneruje nové hodnoty všech tří klíčů, zapíše je do `.env` a restartuje
MCP službu, aby je načetla. Staré klíče okamžitě přestanou platit, takže
hned potom **přepoj connector v Muse** s novým `MCP_WRITE_KEY` (opět jen
přes zabezpečenou stránku). Rotuj při podezření na únik, po použití admin
klíče, nebo preventivně párkrát ročně.

## Řešení potíží

- **Kolize portu Serve**: skript sám zkusí 8444–8450 a zvolený port vypíše.
  Když jsou všechny obsazené, nic nemění a ohlásí to — zkontroluj
  `tailscale serve status`, co porty drží. Inzerty (443) nikdy neruš.
- **`tailscale serve` selhal na oprávnění**: spusť vypsaný příkaz ručně se
  `sudo`, nebo si nastav operátora (`sudo tailscale set --operator=$USER`).
  Pak setup spusť znovu pro ověření; klíče ani služby se nepřepíšou.
- **Služba neběží / padá**: `systemctl --user status etsybrowser-mcp` a
  `journalctl --user -u etsybrowser-mcp -n 50`. Časté příčiny: chybí `.venv`
  nebo závislosti (spusť jednou `bash start.sh`, pak setup znovu), port
  8765 drží MCP ze `start.sh` (viz výše), chyba v `.env`.
- **401 Unauthorized**: klíč v Muse nesedí s `.env` (po rotaci jsi
  nepřepojil connector, nebo je v connectoru read místo write klíče pro
  zápisový nástroj). Zadej aktuální `MCP_WRITE_KEY` znovu přes zabezpečenou
  stránku.
- **403 Forbidden**: buď nástroj vyžaduje vyšší scope (D nástroj s write
  klíčem — to je záměr), nebo chybí MagicDNS host v `MCP_ALLOWED_HOSTS`
  (spusť setup znovu, doplní ho), nebo ACL nepouští zařízení Muse na
  port 8443.
- **503 / connection refused přes Serve**: MCP služba neběží (viz výše),
  notebook spí, nebo tailscale není přihlášený. Lokálně ověř
  `curl -s http://127.0.0.1:8765/health`; když lokálně běží a přes Serve ne,
  je problém v Serve/ACL, ne v aplikaci.
- **GUI na jiném portu než 8080**: 8080 drží jiný proces (často ručně
  spuštěné GUI). GUI si najde další volný port a vypíše ho do journalu
  (`journalctl --user -u etsybrowser-gui`). Ukonči ruční instanci.

## Bezpečnostní pravidla

- **Nikdy Tailscale Funnel.** Funnel vystaví `/mcp` celému internetu;
  Serve ho pouští jen do tvého tailnetu. Skript Funnel nikdy nenastavuje
  a ty ho taky nezapínej.
- Klíče patří jen do `.env` na notebooku (práva 0600) a na zabezpečenou
  stránku Muse. Nikdy do chatu, Gitu, screenshotů ani logů. `.env` je
  v `.gitignore` — nech ho tam.
- MCP server poslouchá jen na `127.0.0.1`; ven vede výhradně Serve cesta
  `/mcp`. GUI ani REST cesty se přes Serve nevystavují.
- Schvalovací brány rozhoduje jen majitel v GUI: publikace, aktivace,
  změna ceny a mazání na Etsy nikdy neproběhnou bez tvého schválení,
  a publikace navíc jen s doloženou licencí produktu.
- Admin klíč (D) zadávej jen na přání a po použití zvaž rotaci.
