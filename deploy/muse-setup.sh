#!/usr/bin/env bash
# muse-setup.sh — vystavení EtsyBrowser MCP serveru pro Muse (bod 111).
#
# Co dělá (idempotentně, opakované spuštění nic nerozbije):
#   1. Zajistí .env v kořeni repa (práva 0600) a vygeneruje do něj klíče
#      MCP_READ_KEY / MCP_WRITE_KEY / MCP_ADMIN_KEY. Existující neprázdné
#      klíče NIKDY nepřepisuje (jen s --rotate-keys) a hodnoty klíčů nikdy
#      nevypisuje — ani na obrazovku, ani do logu.
#   2. Doplní MCP_ALLOWED_HOSTS o MagicDNS jméno tohoto notebooku a nastaví
#      MCP_SERVER_HOST=127.0.0.1 (MCP server poslouchá jen lokálně).
#   3. Nainstaluje systemd user služby etsybrowser-gui a etsybrowser-mcp
#      (restart po pádu) a zapne je.
#   4. Přes Tailscale Serve vystaví JEN cestu /mcp na samostatném HTTPS
#      portu (výchozí 8443), aby nekolidovala s Inzerty na stejném MagicDNS
#      hostu (ta drží https://host/ na portu 443 včetně vlastní /mcp cesty).
#      Stávající Serve konfigurace se nejdřív přečte a zachová; skript nikdy
#      nepoužije Funnel a nikdy neresetuje Serve konfiguraci.
#
# Použití:
#   bash deploy/muse-setup.sh [--dry-run] [--rotate-keys] [--help]
#     --dry-run      nic nemění, jen vypíše plán (včetně příkazů, které
#                    by spustil). Čtení stavu (tailscale status) je povolené.
#     --rotate-keys  přepíše i existující klíče novými (rotace). Po rotaci
#                    je nutné zadat nový MCP_WRITE_KEY do Muse znovu.
#
# Když tailscale chybí nebo není přihlášený, skript pokračuje jen
# s varováním: .env a služby nastaví, Serve přeskočí a v souhrnu vypíše,
# co majitel musí doplnit ručně (MCP_ALLOWED_HOSTS a Serve příkaz).

set -euo pipefail

DRY_RUN=0
ROTATE_KEYS=0

usage() {
    cat <<'EOF'
Použití: bash deploy/muse-setup.sh [--dry-run] [--rotate-keys] [--help]

  --dry-run      Nic nemění, jen vypíše plán a příkazy, které by spustil.
  --rotate-keys  Vygeneruje nové MCP klíče i přes existující (rotace).
                 Bez tohoto přepínače se existující klíče nikdy nepřepisují.
  --help         Tato nápověda.

Skript: zajistí .env (0600) + klíče MCP_READ_KEY/MCP_WRITE_KEY/MCP_ADMIN_KEY
(hodnoty nikdy nevypisuje), doplní MCP_ALLOWED_HOSTS o MagicDNS host,
nainstaluje systemd user služby etsybrowser-gui a etsybrowser-mcp a přes
Tailscale Serve vystaví jen cestu /mcp (samostatný HTTPS port, výchozí 8443,
kvůli Inzerty na 443). Nikdy nepoužívá Funnel ani neresetuje Serve.
EOF
}

for arg in "$@"; do
    case "$arg" in
        --dry-run) DRY_RUN=1 ;;
        --rotate-keys) ROTATE_KEYS=1 ;;
        --help|-h) usage; exit 0 ;;
        *) echo "Neznámý argument: $arg" >&2; usage >&2; exit 2 ;;
    esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
ENV_FILE="$REPO_DIR/.env"
ENV_EXAMPLE="$REPO_DIR/.env.example"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
SERVE_PORT_CANDIDATES="8443 8444 8445 8446 8447 8448 8449 8450"
MCP_PORT="8765"
MAGICDNS_HOST=""
SERVE_PORT=""
SERVE_DONE=0
SYSTEMD_DONE=0
WARNINGS=0

say()  { printf '%s\n' "$*"; }
plan() { printf '  [plán] %s\n' "$*"; }
warn() { printf 'VAROVÁNÍ: %s\n' "$*" >&2; WARNINGS=$((WARNINGS + 1)); }
die()  { printf 'CHYBA: %s\n' "$*" >&2; exit 1; }

if [ "$DRY_RUN" -eq 1 ]; then
    say "== EtsyBrowser: nastavení ovládání přes Muse (DRY-RUN, nic se nemění) =="
else
    say "== EtsyBrowser: nastavení ovládání přes Muse =="
fi
say "Repozitář: $REPO_DIR"
[ "$ROTATE_KEYS" -eq 1 ] && say "Režim rotace klíčů: existující klíče budou přepsány novými."

# ---------------------------------------------------------------- .env ----
# Hodnotu z .env čteme jen interně (porovnání / prázdnost); klíče se nikdy
# nevypisují.
env_get() {
    local key="$1"
    [ -f "$ENV_FILE" ] || return 0
    grep -E "^${key}=" "$ENV_FILE" 2>/dev/null | tail -n 1 | cut -d= -f2- || true
}

# env_set KLÍČ HODNOTA — hodnota jde přes stdin, ne přes argv (není vidět v ps).
# POZOR: python skript musí jít přes -c, ne heredocem — heredoc by stdin
# přepsal a hodnota by se ztratila.
env_set() {
    local key="$1" value="$2"
    printf '%s' "$value" | python3 -c '
import os
import sys

path, key = sys.argv[1], sys.argv[2]
value = sys.stdin.read()
lines = []
if os.path.exists(path):
    with open(path, encoding="utf-8") as fh:
        lines = fh.read().splitlines()
out, replaced = [], False
for line in lines:
    if line.startswith(key + "="):
        if not replaced:
            out.append(f"{key}={value}")
            replaced = True
        # duplicitní řádky stejného klíče zahodíme
    else:
        out.append(line)
if not replaced:
    out.append(f"{key}={value}")
tmp = path + ".tmp-setup"
with open(tmp, "w", encoding="utf-8") as fh:
    fh.write("\n".join(out) + "\n")
os.chmod(tmp, 0o600)
os.replace(tmp, path)
' "$ENV_FILE" "$key"
}

generate_key() {
    if command -v openssl >/dev/null 2>&1; then
        openssl rand -hex 32
    else
        python3 -c 'import secrets; print(secrets.token_hex(32))'
    fi
}

say ""
say "-- 1/4 Soubor .env a klíče --"
if [ -f "$ENV_FILE" ]; then
    say ".env už existuje, zachovávám ho."
    if [ "$DRY_RUN" -eq 1 ]; then
        plan "chmod 600 $ENV_FILE"
    else
        chmod 600 "$ENV_FILE"
    fi
elif [ -f "$ENV_EXAMPLE" ]; then
    if [ "$DRY_RUN" -eq 1 ]; then
        plan "cp $ENV_EXAMPLE $ENV_FILE && chmod 600 $ENV_FILE"
    else
        cp "$ENV_EXAMPLE" "$ENV_FILE"
        chmod 600 "$ENV_FILE"
        say "Vytvořil jsem .env z .env.example (práva 0600). Ostatní hodnoty"
        say "(Etsy API apod.) si doplň podle .env.example."
    fi
else
    warn "Chybí .env i .env.example — vytvořím prázdné .env jen s MCP nastavením."
    if [ "$DRY_RUN" -eq 1 ]; then
        plan "vytvořit prázdné $ENV_FILE (0600)"
    else
        printf '# EtsyBrowser .env (vytvoril deploy/muse-setup.sh)\n' > "$ENV_FILE"
        chmod 600 "$ENV_FILE"
    fi
fi

ensure_key() {
    local key="$1" existing
    existing="$(env_get "$key")"
    if [ -n "$existing" ] && [ "$ROTATE_KEYS" -eq 0 ]; then
        say "$key: už je nastavený, zachovávám (hodnotu nezobrazuji)."
        return
    fi
    if [ "$DRY_RUN" -eq 1 ]; then
        if [ -n "$existing" ]; then
            plan "$key: rotace — vygeneroval bych nový klíč a přepsal starý."
        else
            plan "$key: vygeneroval bych nový klíč (openssl rand -hex 32) a zapsal do .env."
        fi
        return
    fi
    env_set "$key" "$(generate_key)"
    if [ -n "$existing" ]; then
        say "$key: rotace hotová, nový klíč je v .env (hodnotu nezobrazuji)."
    else
        say "$key: vygenerován a zapsán do .env (hodnotu nezobrazuji)."
    fi
}

ensure_key MCP_READ_KEY
ensure_key MCP_WRITE_KEY
ensure_key MCP_ADMIN_KEY

# MCP server smí poslouchat jen lokálně; ven ho pouští výhradně Serve.
current_host="$(env_get MCP_SERVER_HOST)"
if [ "$current_host" = "127.0.0.1" ]; then
    say "MCP_SERVER_HOST=127.0.0.1 už je nastaveno."
else
    [ -n "$current_host" ] && [ "$current_host" != "localhost" ] && \
        warn "MCP_SERVER_HOST bylo '$current_host' — přepisuji na 127.0.0.1 (server nesmí poslouchat ven)."
    if [ "$DRY_RUN" -eq 1 ]; then
        plan "nastavit MCP_SERVER_HOST=127.0.0.1 v .env"
    else
        env_set MCP_SERVER_HOST "127.0.0.1"
        say "MCP_SERVER_HOST=127.0.0.1 nastaveno."
    fi
fi

current_port="$(env_get MCP_SERVER_PORT)"
if [ -n "$current_port" ]; then
    case "$current_port" in
        *[!0-9]*) warn "MCP_SERVER_PORT='$current_port' není číslo — používám 8765."
                  current_port="" ;;
    esac
fi
if [ -n "$current_port" ]; then
    MCP_PORT="$current_port"
    say "MCP_SERVER_PORT=$MCP_PORT (z .env, zachovávám)."
elif [ "$DRY_RUN" -eq 1 ]; then
    plan "nastavit MCP_SERVER_PORT=8765 v .env"
else
    env_set MCP_SERVER_PORT "8765"
    say "MCP_SERVER_PORT=8765 nastaveno."
fi

# ------------------------------------------------------------- Tailscale ----
say ""
say "-- 2/4 Tailscale a MagicDNS host --"
if command -v tailscale >/dev/null 2>&1; then
    MAGICDNS_HOST="$(tailscale status --json 2>/dev/null | python3 -c '
import json, sys
try:
    data = json.load(sys.stdin)
    print((data.get("Self") or {}).get("DNSName", "").rstrip("."))
except Exception:
    print("")
' || true)"
fi
if [ -n "$MAGICDNS_HOST" ]; then
    say "MagicDNS host tohoto notebooku: $MAGICDNS_HOST"
else
    warn "Nepodařilo se zjistit MagicDNS host (tailscale chybí, neběží, nebo není přihlášený)."
    warn "Pokračuji bez něj: MCP_ALLOWED_HOSTS a Tailscale Serve budeš muset doplnit ručně"
    warn "podle docs/muse-ovladani-navod.md. Klíče a služby nastavím i tak."
fi

if [ -n "$MAGICDNS_HOST" ]; then
    allowed="$(env_get MCP_ALLOWED_HOSTS)"
    case ",$allowed," in
        *",$MAGICDNS_HOST,"*)
            say "MCP_ALLOWED_HOSTS už MagicDNS host obsahuje." ;;
        *)
            if [ -n "$allowed" ]; then
                new_allowed="$allowed,$MAGICDNS_HOST"
            else
                new_allowed="$MAGICDNS_HOST"
            fi
            if [ "$DRY_RUN" -eq 1 ]; then
                plan "nastavit MCP_ALLOWED_HOSTS=$new_allowed v .env"
            else
                env_set MCP_ALLOWED_HOSTS "$new_allowed"
                say "MCP_ALLOWED_HOSTS doplněno o MagicDNS host."
            fi
            ;;
    esac
fi

# --------------------------------------------------------------- systemd ----
say ""
say "-- 3/4 systemd user služby (GUI + MCP, restart po pádu) --"
if [ -x "$REPO_DIR/.venv/bin/python" ]; then
    PYTHON_BIN="$REPO_DIR/.venv/bin/python"
else
    PYTHON_BIN="$(command -v python3 || true)"
    warn "Nenašel jsem $REPO_DIR/.venv — služby použijí systémový python3."
    warn "Závislosti nemusí být nainstalované; doporučuji nejdřív bash start.sh"
    warn "(vytvoří .venv) a pak setup spustit znovu."
fi
[ -n "$PYTHON_BIN" ] || die "Nenašel jsem python3 ani .venv. Nainstaluj Python 3 a zkus to znovu."
say "Python pro služby: $PYTHON_BIN"

render_unit() {
    # render_unit ZDROJ CÍL — dosadí __REPO_DIR__ a __PYTHON__.
    local src="$1" dst="$2"
    python3 - "$src" "$dst" "$REPO_DIR" "$PYTHON_BIN" <<'PYEOF'
import sys

src, dst, repo, python = sys.argv[1:5]
with open(src, encoding="utf-8") as fh:
    text = fh.read()
text = text.replace("__REPO_DIR__", repo).replace("__PYTHON__", python)
with open(dst, "w", encoding="utf-8") as fh:
    fh.write(text)
PYEOF
}

systemctl_user_ok() {
    command -v systemctl >/dev/null 2>&1 && \
        systemctl --user show-environment >/dev/null 2>&1
}

if [ "$DRY_RUN" -eq 1 ]; then
    plan "mkdir -p $UNIT_DIR"
    plan "nainstalovat $UNIT_DIR/etsybrowser-gui.service (WorkingDirectory=$REPO_DIR, ExecStart=$PYTHON_BIN -m gui)"
    plan "nainstalovat $UNIT_DIR/etsybrowser-mcp.service (WorkingDirectory=$REPO_DIR, ExecStart=$PYTHON_BIN -m mcp_server.server)"
    plan "systemctl --user daemon-reload"
    plan "systemctl --user enable --now etsybrowser-gui.service etsybrowser-mcp.service"
    [ "$ROTATE_KEYS" -eq 1 ] && plan "systemctl --user restart etsybrowser-mcp.service (nové klíče)"
    SYSTEMD_DONE=1
elif ! systemctl_user_ok; then
    warn "systemctl --user není dostupný (chybí systemd user session)."
    warn "Služby nenainstaluji. Po přihlášení do grafického prostředí spusť setup znovu,"
    warn "nebo jednotky z deploy/ nainstaluj ručně podle docs/muse-ovladani-navod.md."
else
    mkdir -p "$UNIT_DIR"
    render_unit "$SCRIPT_DIR/etsybrowser-gui.service" "$UNIT_DIR/etsybrowser-gui.service"
    render_unit "$SCRIPT_DIR/etsybrowser-mcp.service" "$UNIT_DIR/etsybrowser-mcp.service"
    say "Jednotky nainstalovány do $UNIT_DIR."
    systemctl --user daemon-reload
    systemctl --user enable --now etsybrowser-gui.service etsybrowser-mcp.service
    if [ "$ROTATE_KEYS" -eq 1 ]; then
        # enable --now běžící službu nerestartuje; nové klíče musí načíst.
        systemctl --user restart etsybrowser-mcp.service
        say "MCP služba restartována, aby načetla nové klíče."
    fi
    SYSTEMD_DONE=1
    say "Služby etsybrowser-gui a etsybrowser-mcp běží (ověření: systemctl --user status etsybrowser-mcp)."
fi

# --------------------------------------------------------- Tailscale Serve ----
say ""
say "-- 4/4 Tailscale Serve: jen cesta /mcp (Inzerty zůstává nedotčená) --"
# Cíl obsahuje i cestu /mcp: backend MCP endpoint žije na /mcp, stejně jako
# u Inzerty (--set-path=/mcp http://127.0.0.1:3001/mcp).
SERVE_TARGET="http://127.0.0.1:${MCP_PORT}/mcp"

if [ -z "$MAGICDNS_HOST" ]; then
    warn "Serve přeskočen (neznám MagicDNS host). Až bude tailscale přihlášený, spusť setup znovu,"
    warn "nebo ručně: tailscale serve --bg --https=8443 --set-path=/mcp $SERVE_TARGET"
else
    # Nejdřív přečíst stávající konfiguraci: zachovat Inzerty, najít případnou
    # už existující EtsyBrowser cestu (idempotence) a volný HTTPS port.
    serve_status_json="$(tailscale serve status --json 2>/dev/null || printf '{}')"
    serve_decision="$(printf '%s' "$serve_status_json" | python3 -c '
import json, sys

mcp_port = sys.argv[1]
candidates = [int(p) for p in sys.argv[2].split()]
try:
    data = json.load(sys.stdin) or {}
except Exception:
    data = {}
occupied = set()
ours = None
for port in (data.get("TCP") or {}):
    try:
        occupied.add(int(port))
    except ValueError:
        pass
for hostport, web in (data.get("Web") or {}).items():
    try:
        port = int(hostport.rsplit(":", 1)[1])
    except (IndexError, ValueError):
        continue
    occupied.add(port)
    for path, handler in ((web or {}).get("Handlers") or {}).items():
        proxy = (handler or {}).get("Proxy", "")
        if path == "/mcp" and (
            proxy.startswith(f"http://127.0.0.1:{mcp_port}")
            or proxy.startswith(f"http://localhost:{mcp_port}")
        ):
            ours = port
if ours is not None:
    print(f"OURS {ours}")
else:
    for port in candidates:
        if port not in occupied:
            print(f"FREE {port}")
            break
    else:
        print("NONE 0")
' "$MCP_PORT" "$SERVE_PORT_CANDIDATES")"
    serve_kind="${serve_decision%% *}"
    SERVE_PORT="${serve_decision##* }"

    case "$serve_kind" in
        OURS)
            SERVE_DONE=1
            say "EtsyBrowser /mcp už je přes Serve vystavený na portu $SERVE_PORT — nic neměním (Inzerty nedotčena)."
            ;;
        FREE)
            if [ "$SERVE_PORT" != "8443" ]; then
                say "Port 8443 je obsazený jinou službou, používám volný port $SERVE_PORT."
            fi
            if [ "$DRY_RUN" -eq 1 ]; then
                plan "tailscale serve --bg --https=$SERVE_PORT --set-path=/mcp $SERVE_TARGET"
                SERVE_DONE=1
            elif tailscale serve --bg --https="$SERVE_PORT" --set-path=/mcp "$SERVE_TARGET"; then
                SERVE_DONE=1
                say "Serve nastaven: https://$MAGICDNS_HOST:$SERVE_PORT/mcp -> $SERVE_TARGET"
                say "Stávající konfigurace (Inzerty) zůstala zachovaná. Aktuální stav:"
                tailscale serve status || true
            else
                warn "Příkaz tailscale serve selhal (často chybí oprávnění operátora)."
                warn "Zkus ho ručně, případně se sudo: sudo tailscale serve --bg --https=$SERVE_PORT --set-path=/mcp $SERVE_TARGET"
                warn "Ostatní kroky (klíče, služby) jsou hotové; po ručním Serve spusť setup znovu pro ověření."
            fi
            ;;
        *)
            warn "Všechny kandidátní HTTPS porty ($SERVE_PORT_CANDIDATES) jsou v Serve obsazené."
            warn "Nic neměním. Zkontroluj 'tailscale serve status' a uvolni port, nebo Serve nastav ručně."
            ;;
    esac
fi

# ---------------------------------------------------------------- souhrn ----
say ""
say "== Souhrn =="
if [ -n "$MAGICDNS_HOST" ] && [ -n "$SERVE_PORT" ] && [ "$SERVE_PORT" != "0" ]; then
    say "MCP endpoint pro Muse: https://$MAGICDNS_HOST:$SERVE_PORT/mcp"
else
    say "MCP endpoint pro Muse: https://<MagicDNS-host>:8443/mcp (host doplníš po přihlášení tailscale)"
fi
[ "$SYSTEMD_DONE" -eq 1 ] && say "Služby: etsybrowser-gui (127.0.0.1:8080), etsybrowser-mcp (127.0.0.1:$MCP_PORT)."
[ "$SERVE_DONE" -eq 1 ] || say "Serve zatím není nastavený — viz varování výše."
[ "$WARNINGS" -gt 0 ] && say "Počet varování: $WARNINGS (viz výše)."

say ""
say "Co ještě musíš udělat ty (majitel):"
say "  1. Před spuštěním setupu na notebooku vždy nejdřív git pull."
say "  2. Ověř: tailscale serve status  (Inzerty na 443 + EtsyBrowser /mcp navíc)"
say "          systemctl --user status etsybrowser-mcp etsybrowser-gui"
say "          curl -s http://127.0.0.1:$MCP_PORT/health"
say "  3. Zadej MCP_WRITE_KEY na zabezpečené stránce Muse (hodnotu najdeš"
say "     v $ENV_FILE; skript ji záměrně nevypisuje). Nikdy klíč neposílej v chatu."
say "     Admin klíč zadávej jen na výslovné přání, běžná práce jede na write klíči."
say "  4. Pokud máš v Tailscale ACL omezené zařízení Muse jen na port 443,"
say "     povol mu i port ${SERVE_PORT:-8443} tohoto notebooku, jinak se nepřipojí."
say ""
say "Bezpečnost: NIKDY nepoužívej Tailscale Funnel (ten vystaví /mcp celému"
say "internetu). Serve stačí — přístup má jen tvůj tailnet a klíč. Schvalovací"
say "brány (publikace, ceny, mazání) dál rozhoduješ jen ty v GUI."
say "Podrobný návod: docs/muse-ovladani-navod.md"

if [ "$DRY_RUN" -eq 1 ]; then
    say ""
    say "DRY-RUN: nic se nezměnilo. Pro skutečné nastavení spusť bez --dry-run."
fi
