#!/usr/bin/env bash
# Spusti GUI jednim prikazem:  bash start.sh
# Pri prvnim spusteni vytvori virtualni prostredi a nainstaluje zavislosti.
set -euo pipefail
cd "$(dirname "$0")"

if [ ! -d .venv ]; then
  echo "Vytvarim virtualni prostredi (.venv)..."
  python3 -m venv .venv
fi
# shellcheck disable=SC1091
source .venv/bin/activate

if [ ! -f .venv/.deps_installed ] || [ requirements.txt -nt .venv/.deps_installed ]; then
  echo "Instaluji zavislosti..."
  pip install --quiet --upgrade pip
  pip install --quiet -r requirements.txt
  touch .venv/.deps_installed
fi

# MCP/OpenAPI server (port 8765) startuje vedle GUI (port 8080).
# Vypnutí paralelniho startu: MCP_AUTOSTART=0 bash start.sh
MCP_PID=""
if [ "${MCP_AUTOSTART:-1}" != "0" ]; then
  mkdir -p logs
  echo "Spoustim MCP server na portu ${MCP_SERVER_PORT:-8765} (log: logs/mcp_server.log)..."
  python -m mcp_server.server >> logs/mcp_server.log 2>&1 &
  MCP_PID=$!
fi

cleanup() {
  if [ -n "$MCP_PID" ]; then
    kill "$MCP_PID" 2>/dev/null || true
  fi
}
trap cleanup EXIT

python -m gui
