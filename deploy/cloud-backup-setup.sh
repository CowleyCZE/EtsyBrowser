#!/usr/bin/env bash
# cloud-backup-setup.sh — jednorázové nastavení šifrované zálohy
# EtsyBrowseru na Google Drive přes rclone (body 19 a 76).
#
# Co dělá idempotentně:
#   1. Zkontroluje Python z .venv a přítomnost rclone.
#   2. Pokud chybí veřejný klíč zálohy, vygeneruje pár klíčů.
#      Veřejný klíč zůstane v data/, soukromý klíč se zapíše do
#      ~/Downloads/etsybrowser-backup-private-key.pem (0600) a majitel
#      ho musí přesunout mimo notebook. Existující klíče se nikdy
#      nepřepisují.
#   3. Nainstaluje systemd user službu + týdenní timer.
#   4. Timer zapne jen tehdy, když je rclone remote
#      etsybrowser-drive nastavený a veřejný klíč existuje
#      (nebo když majitel výslovně použije --enable).
#
# OAuth přihlášení rclone skript nedělá: Client ID/Secret a souhlas
# s Google účtem zadává majitel ručně podle docs/cloudove-zalohy.md.
# Tajemství se nikdy nevypisují.
#
# Použití:
#   bash deploy/cloud-backup-setup.sh [--dry-run] [--enable]
#                                     [--private-key CESTA]

set -euo pipefail

DRY_RUN=0
FORCE_ENABLE=0
PRIVATE_KEY="$HOME/Downloads/etsybrowser-backup-private-key.pem"

usage() {
    cat <<'EOF'
Použití: bash deploy/cloud-backup-setup.sh [--dry-run] [--enable]
                                           [--private-key CESTA]

  --dry-run          Nic nemění, jen vypíše plán a připravenost.
  --enable           Zapnout týdenní timer i bez ověřeného rclone remote.
  --private-key      Kam při generování zapsat soukromý klíč
                     (výchozí ~/Downloads/etsybrowser-backup-private-key.pem).
  --help             Tato nápověda.

Po nastavení rclone remote etsybrowser-drive skript spusť znovu;
teprve potom se timer zapne. Soukromý klíč přesuň mimo notebook.
EOF
}

while [ "$#" -gt 0 ]; do
    case "$1" in
        --dry-run) DRY_RUN=1 ;;
        --enable) FORCE_ENABLE=1 ;;
        --private-key)
            [ "$#" -ge 2 ] || { echo "CHYBA: --private-key vyžaduje cestu." >&2; exit 2; }
            PRIVATE_KEY="$2"
            shift
            ;;
        --help|-h) usage; exit 0 ;;
        *) echo "Neznámý argument: $1" >&2; usage >&2; exit 2 ;;
    esac
    shift
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"
PUBLIC_KEY="$REPO_DIR/data/cloud-backup-public-key.pem"
REMOTE_NAME="${ETSYBROWSER_BACKUP_REMOTE:-etsybrowser-drive}"
RCLONE_CONFIG_FILE="${RCLONE_CONFIG:-${XDG_CONFIG_HOME:-$HOME/.config}/rclone/rclone.conf}"
WARNINGS=0
READY=1

say()  { printf '%s\n' "$*"; }
plan() { printf '  [plán] %s\n' "$*"; }
warn() { printf 'VAROVÁNÍ: %s\n' "$*" >&2; WARNINGS=$((WARNINGS + 1)); READY=0; }
die()  { printf 'CHYBA: %s\n' "$*" >&2; exit 1; }

if [ -x "$REPO_DIR/.venv/bin/python" ]; then
    PYTHON="$REPO_DIR/.venv/bin/python"
else
    PYTHON="$(command -v python3 || true)"
fi
[ -n "$PYTHON" ] || die "Python 3 nebyl nalezen. Nejdřív vytvoř .venv podle setup.md."

if [ "$DRY_RUN" -eq 1 ]; then
    say "== EtsyBrowser: nastavení cloud zálohy (DRY-RUN, nic se nemění) =="
else
    say "== EtsyBrowser: nastavení cloud zálohy =="
fi
say "Repozitář: $REPO_DIR"
say "Python: $PYTHON"

if ! "$PYTHON" -c 'import cryptography, manager.cloud_backup_sync' >/dev/null 2>&1; then
    if [ "$DRY_RUN" -eq 1 ]; then
        warn "Python zatím neumí importovat cryptography/manager.cloud_backup_sync (chybí závislosti?)."
    else
        die "Python neumí importovat cryptography/manager.cloud_backup_sync. Zkontroluj .venv a requirements.txt."
    fi
fi

say ""
say "-- 1/4 rclone --"
if command -v rclone >/dev/null 2>&1; then
    say "rclone je nainstalovaný: $(command -v rclone)"
    if rclone listremotes 2>/dev/null | grep -qx "${REMOTE_NAME}:"; then
        say "rclone remote ${REMOTE_NAME} je nastavený."
        # Výstup config show obsahuje tajemství; čteme ho jen interně
        # a ven pouštíme pouze scope a ano/ne u vlastního Client ID.
        RCLONE_SHOW="$(rclone config show "${REMOTE_NAME}:" 2>/dev/null || true)"
        RCLONE_SCOPE="$(printf '%s\n' "$RCLONE_SHOW" | sed -n 's/^scope[[:space:]]*=[[:space:]]*//p' | tail -n 1)"
        RCLONE_CLIENT_ID="$(printf '%s\n' "$RCLONE_SHOW" | sed -n 's/^client_id[[:space:]]*=[[:space:]]*//p' | tail -n 1)"
        unset RCLONE_SHOW
        if [ "$RCLONE_SCOPE" != "drive.file" ]; then
            warn "rclone remote má scope '${RCLONE_SCOPE:-neznámý}', očekává se drive.file."
            say "Změň scope podle docs/cloudove-zalohy.md a remote znovu autorizuj."
        fi
        if [ -z "$RCLONE_CLIENT_ID" ]; then
            warn "rclone remote nemá vlastní Client ID; sdílené Client ID rclone se ruší."
            say "Vytvoř vlastní Client ID podle docs/cloudove-zalohy.md."
        fi
        unset RCLONE_SCOPE RCLONE_CLIENT_ID
    else
        warn "rclone remote ${REMOTE_NAME} zatím není nastavený."
        say "Nastav ho podle docs/cloudove-zalohy.md příkazem: rclone config"
        say "Potom tento setup spusť znovu."
    fi
else
    warn "rclone není nainstalovaný."
    say "Na Linux Mintu ho nainstaluješ příkazem:"
    say "  sudo apt update && sudo apt install -y rclone"
    say "Potom nastav remote podle docs/cloudove-zalohy.md a setup zopakuj."
fi

if [ -f "$RCLONE_CONFIG_FILE" ]; then
    if [ "$DRY_RUN" -eq 1 ]; then
        plan "chmod 600 $RCLONE_CONFIG_FILE"
    else
        chmod 600 "$RCLONE_CONFIG_FILE"
        say "Konfigurace rclone má práva 0600."
    fi
fi

say ""
say "-- 2/4 Klíče šifrování zálohy --"
if [ -f "$PUBLIC_KEY" ]; then
    say "Veřejný klíč už existuje: $PUBLIC_KEY"
    say "Existující klíče nepřepisuji."
elif [ -e "$PRIVATE_KEY" ]; then
    warn "Veřejný klíč chybí, ale soukromý klíč už existuje: $PRIVATE_KEY"
    say "Nic nepřepisuji. Soubor nejdřív bezpečně přesuň/ přejmenuj"
    say "a setup spusť znovu, nebo použij --private-key s jinou cestou."
elif [ "$DRY_RUN" -eq 1 ]; then
    plan "vygenerovat pár klíčů: veřejný do $PUBLIC_KEY"
    plan "soukromý do $PRIVATE_KEY (0600); potom ho přesunout mimo notebook"
    READY=0
else
    mkdir -p "$(dirname "$PRIVATE_KEY")"
    (cd "$REPO_DIR" && "$PYTHON" -m manager.cloud_backup_sync keygen \
        --public-key "$PUBLIC_KEY" --private-key "$PRIVATE_KEY")
    say ""
    say "DŮLEŽITÉ: Soukromý klíč je teď v $PRIVATE_KEY"
    say "Přesuň ho mimo notebook do správce hesel nebo na externí disk"
    say "a lokální kopii smaž. Bez něj nepůjde zálohy obnovit."
fi

say ""
say "-- 3/4 systemd user služba a timer --"
install_unit() {
    local source="$1" target="$2"
    if [ "$DRY_RUN" -eq 1 ]; then
        plan "nainstalovat $target z $source"
        return
    fi
    mkdir -p "$UNIT_DIR"
    sed -e "s|__REPO_DIR__|$REPO_DIR|g" -e "s|__PYTHON__|$PYTHON|g" \
        "$source" > "$target.tmp"
    chmod 644 "$target.tmp"
    mv "$target.tmp" "$target"
    say "Nainstalováno: $target"
}

install_unit "$SCRIPT_DIR/etsybrowser-cloud-backup.service" \
    "$UNIT_DIR/etsybrowser-cloud-backup.service"
install_unit "$SCRIPT_DIR/etsybrowser-cloud-backup.timer" \
    "$UNIT_DIR/etsybrowser-cloud-backup.timer"

if command -v systemctl >/dev/null 2>&1; then
    if [ "$DRY_RUN" -eq 1 ]; then
        plan "systemctl --user daemon-reload"
    else
        systemctl --user daemon-reload
    fi
else
    warn "systemctl nebyl nalezen; timer nelze zapnout automaticky."
fi

say ""
say "-- 4/4 Zapnutí týdenního timeru --"
if [ "$FORCE_ENABLE" -eq 1 ] || [ "$READY" -eq 1 ]; then
    if [ "$DRY_RUN" -eq 1 ]; then
        plan "systemctl --user enable --now etsybrowser-cloud-backup.timer"
    elif command -v systemctl >/dev/null 2>&1; then
        systemctl --user enable --now etsybrowser-cloud-backup.timer
        say "Timer je zapnutý: neděle 03:30 + náhodných až 30 minut."
        say "Když bude notebook vypnutý, záloha doběhne po dalším startu."
    fi
else
    say "Timer zatím nezapínám, protože záloha není připravená."
    say "Po nastavení rclone remote a klíčů spusť znovu:"
    say "  bash deploy/cloud-backup-setup.sh"
fi

say ""
if [ "$WARNINGS" -gt 0 ]; then
    say "Hotovo s $WARNINGS varováním(i). Další kroky jsou v docs/cloudove-zalohy.md."
else
    say "Hotovo. První zálohu můžeš spustit příkazem:"
    say "  $PYTHON -m manager.cloud_backup_sync run"
fi
