"""Stdio vstup MCP serveru pro lokální CLI klienty: `python -m mcp_server`.

HTTP varianta (Streamable HTTP + OpenAPI) běží přes `python -m mcp_server.server`.
Stdio neposlouchá na síti a nepoužívá Bearer token (lokální proces uživatele).
"""

from __future__ import annotations


def main() -> None:
    from mcp_server.server import build_mcp

    mcp = build_mcp()
    mcp.run()  # výchozí transport: stdio


if __name__ == "__main__":
    main()
