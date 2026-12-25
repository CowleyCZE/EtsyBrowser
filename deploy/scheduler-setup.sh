#!/usr/bin/env bash
# Instalace systemd user jednotek scheduleru bodu 138.
# Výchozí: jen nainstaluje jednotky, timer NEzapíná.
# Použití: bash deploy/scheduler-setup.sh [--dry-run] [--enable]
set -euo pipefail

DRY_RUN=0
ENABLE=0
for arg in "$@"; do
  case "$arg" in
    --dry-run) DRY_RUN=1 ;;
    --enable) ENABLE=1 ;;
    *) echo "Neznámý argument: $arg" >&2; exit 2 ;;
  esac
done

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
PYTHON_BIN="$(command -v python3)"
UNIT_DIR="${XDG_CONFIG_HOME:-$HOME/.config}/systemd/user"

install_unit() {
  local source="$1" target="$2"
  if [ "$DRY_RUN" = 1 ]; then
    echo "[dry-run] nainstaloval bych $source -> $target"
    return
  fi
  mkdir -p "$UNIT_DIR"
  sed -e "s|__REPO_DIR__|$REPO_DIR|g" -e "s|__PYTHON__|$PYTHON_BIN|g" \
    "$source" > "$target"
  echo "Nainstalováno: $target"
}

install_unit "$SCRIPT_DIR/etsybrowser-scheduler.service" \
  "$UNIT_DIR/etsybrowser-scheduler.service"
install_unit "$SCRIPT_DIR/etsybrowser-scheduler.timer" \
  "$UNIT_DIR/etsybrowser-scheduler.timer"

if [ "$DRY_RUN" = 1 ]; then
  echo "[dry-run] systemctl --user daemon-reload"
  if [ "$ENABLE" = 1 ]; then
    echo "[dry-run] systemctl --user enable --now etsybrowser-scheduler.timer"
  else
    echo "Timer zůstává vypnutý; zapnutí jen vědomě přes --enable."
  fi
  exit 0
fi

systemctl --user daemon-reload
if [ "$ENABLE" = 1 ]; then
  systemctl --user enable --now etsybrowser-scheduler.timer
  echo "Scheduler timer je zapnutý; jednotlivé úlohy se zapínají v GUI /manager/autonomy."
else
  echo "Jednotky jsou nainstalované, timer je vypnutý."
  echo "Zapnutí majitelem: systemctl --user enable --now etsybrowser-scheduler.timer"
fi
