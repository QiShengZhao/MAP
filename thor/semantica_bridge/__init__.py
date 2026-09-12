"""HTTP-to-stdio MCP bridge for Semantica.

Semantica's native MCP server (``python -m semantica.mcp_server``) speaks
JSON-RPC over stdio.  Thor's :class:`~thor.llm_runtime.mcp_client.McpClient`
speaks JSON-RPC over HTTP.  This package bridges the two so Thor can reach
Semantica's retrieval, reasoning, and graph tools through its existing
governed MCP path (``McpServerDef`` → ``McpClient`` → ``call_tool``).

env isolation: each container holds exactly one graph, loaded from
``SEMANTICA_KG_PATH``.  Sim and prod deployments use separate containers
with separate graph files — no shared process state, no cross-env leakage.
"""
