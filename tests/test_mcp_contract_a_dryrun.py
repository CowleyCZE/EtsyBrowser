"""Contract testy MCP nástrojů (ETS-04) a pojistka dry-run režimu (ETS-03).

- Každý MCP nástroj má JSON schéma vstupů (FastMCP ho odvozuje z typových
  anotací); test ověří tvar schématu pro všech 249 nástrojů, ne jen vzorek.
- Nástroje tříd X (externí/Etsy/AI kvóta) a D (destruktivní) musí mít
  výchozí ``dry_run=True`` – bez výslovného přepnutí nic nezapisují.
- Dvoufázové nástroje (CONFIRM_TOOLS) musí mít parametr ``confirm_token``.
- Katalog docs/mcp-tool-catalog.json musí odpovídat registru TOOL_RISK.
- Výstupní obálka MCPToolResult má stabilní schéma.

Snímky schémat pro Muse/dokumentaci generuje
``python -m mcp_server.export_tool_schemas`` (docs/mcp-tool-schemas.json).
"""
import asyncio
import inspect
import json
import os

from mcp_server import access, service_layer
from mcp_server import server as mcp_server_mod

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _signature(name):
    return inspect.signature(service_layer.TOOLS[name])


def test_registr_odpovida_tool_risk_a_katalogu():
    assert set(service_layer.TOOLS) == set(access.TOOL_RISK)
    with open(os.path.join(ROOT, "docs", "mcp-tool-catalog.json"),
              encoding="utf-8") as fh:
        catalog = json.load(fh)
    assert {tool["name"] for tool in catalog["tools"]} == set(access.TOOL_RISK)


def test_x_a_d_nastroje_maji_vychozi_dry_run_true():
    """ETS-03: bez potvrzení/přepnutí externí ani destruktivní nástroj nezapisuje."""
    offenders = []
    for name, risk in sorted(access.TOOL_RISK.items()):
        if risk not in ("X", "D"):
            continue
        params = _signature(name).parameters
        if "dry_run" not in params or params["dry_run"].default is not True:
            offenders.append(name)
    assert offenders == [], (
        "X/D nástroje bez výchozího dry_run=True: " + ", ".join(offenders))


# Dvoufázové nástroje, které registr rizik řadí do W (lokální zápis),
# ne X/D – dvoufázovost u nich plyne z destruktivního úklidu souborů,
# ne z externího přístupu. Výjimka je vědomá, viz docs/evidence-generovani.md.
CONFIRM_W_VYJIMKY = {"manager_generation_retention_cleanup"}


def test_confirm_nastroje_maji_confirm_token_a_jsou_x_nebo_d():
    for name in sorted(access.CONFIRM_TOOLS):
        if name not in CONFIRM_W_VYJIMKY:
            assert access.TOOL_RISK[name] in ("X", "D"), name
        assert "confirm_token" in _signature(name).parameters, name


def test_kazdy_nastroj_ma_json_schema_vstupu(monkeypatch):
    """ETS-04: tools/list vrací pro každý nástroj platné vstupní schéma."""
    monkeypatch.setenv("MCP_ADMIN_KEY", "test-admin")
    monkeypatch.delenv("MCP_API_TOKEN", raising=False)
    settings = service_layer.load_settings()
    mcp = mcp_server_mod.build_mcp(settings)

    async def list_tools():
        from fastmcp import Client

        token = access.current_scope.set("admin")
        try:
            async with Client(mcp) as client:
                return await client.list_tools()
        finally:
            access.current_scope.reset(token)

    tools = asyncio.run(list_tools())
    assert {tool.name for tool in tools} == set(access.TOOL_RISK)
    for tool in tools:
        schema = getattr(tool, "inputSchema", None) or getattr(
            tool, "input_schema", None)
        assert isinstance(schema, dict), tool.name
        assert schema.get("type") == "object", tool.name
        properties = schema.get("properties") or {}
        assert isinstance(properties, dict), tool.name
        assert set(schema.get("required") or []) <= set(properties), tool.name
        # Výchozí dry_run ve schématu (pokud ho FastMCP uvádí) nesmí
        # u X/D nástrojů slibovat živé provedení.
        dry = properties.get("dry_run") or {}
        if access.TOOL_RISK[tool.name] in ("X", "D") and "default" in dry:
            assert dry["default"] is True, tool.name


def test_vystupni_obalka_ma_stabilni_schema():
    schema = service_layer.MCPToolResult.model_json_schema()
    assert schema["type"] == "object"
    assert {"ok", "tool"} <= set(schema["required"])
    assert {"ok", "tool", "data", "error", "audited", "duration_ms"} <= set(
        schema["properties"])
