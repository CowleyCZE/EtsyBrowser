"""MCP/OpenAPI servisní vrstva EtsyBrowseru (MCP-1).

Zapouzdřuje skutečné funkce modulů ``manager/``, ``gui/``,
``automation/`` a ``src/jobs`` do typovaných funkcí s jednotným
obálkovým výsledkem :class:`MCPToolResult`. Každé volání se audituje
do ``change_log`` (actor ``mcp_server``), loguje přes ``src/logger.py``
a nikdy neprostit tajemství. Živé Etsy volají jen nástroje výslovně
označené jako ``etsy_*`` — testy je mockují (offline strategie, bod 62).
"""
