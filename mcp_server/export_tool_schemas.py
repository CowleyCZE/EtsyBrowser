"""Export JSON schémat MCP nástrojů do docs/mcp-tool-schemas.json (ETS-04).

FastMCP odvozuje vstupní schéma každého nástroje z typových anotací;
tenhle skript je vysype do souboru, aby Muse i člověk viděli přesný tvar
vstupů bez spuštění serveru a aby změna rozhraní byla vidět v diffu.

Použití:
    python -m mcp_server.export_tool_schemas [--output docs/mcp-tool-schemas.json]

Po změně signatury nástroje soubor přegeneruj a commitni společně se změnou;
tvar schémat hlídá tests/test_mcp_contract_a_dryrun.py.
"""
from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from mcp_server import access, service_layer
from mcp_server import server as mcp_server_mod


async def _collect() -> dict:
    from fastmcp import Client

    mcp = mcp_server_mod.build_mcp(service_layer.load_settings())
    token = access.current_scope.set("admin")
    try:
        async with Client(mcp) as client:
            tools = await client.list_tools()
    finally:
        access.current_scope.reset(token)
    return {
        "generated_from": "FastMCP tools/list (admin scope) + mcp_server/access.py TOOL_RISK",
        "output_envelope_schema": service_layer.MCPToolResult.model_json_schema(),
        "tools": [
            {
                "name": tool.name,
                "risk": access.TOOL_RISK.get(tool.name),
                "confirm_required": tool.name in access.CONFIRM_TOOLS,
                "input_schema": getattr(tool, "inputSchema", None)
                or getattr(tool, "input_schema", None),
            }
            for tool in sorted(tools, key=lambda t: t.name)
        ],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Export schémat MCP nástrojů.")
    parser.add_argument("--output", default="docs/mcp-tool-schemas.json")
    args = parser.parse_args(argv)
    payload = asyncio.run(_collect())
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Schémata {len(payload['tools'])} nástrojů zapsána: {output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
