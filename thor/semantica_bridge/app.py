"""Thin ASGI app that exposes Semantica's stdio MCP handler over HTTP.

The bridge imports ``semantica.mcp_server._handle`` (the same function the
stdio loop calls) and dispatches each HTTP POST to it inside a worker
thread — the handler is synchronous and may do spaCy / embedding work.

Protocol contract (what Thor's McpClient expects):

* ``POST /`` with a JSON-RPC 2.0 body → JSON response (or 202 for
  notifications, which have no ``id``).
* On ``initialize`` the bridge mints an ``mcp-session-id`` response header
  so the client's session-tracking code is satisfied.
* ``GET /healthz`` — liveness probe that never touches the graph.
* ``GET /readyz`` — readiness probe that confirms the graph loaded.

Auth: when ``SEMANTICA_API_KEY`` is set, the bridge checks ``Authorization:
Bearer <key>``.  In the internal Compose network the key is optional —
governance is enforced at the Thor ``McpServerDef`` layer (the
``X-MAP-MCP-Agent-ID`` header is resolved to a signed assertion by
``_runtime_headers`` before the request reaches the bridge).
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import uuid

from fastapi import FastAPI, Response
from fastapi.responses import JSONResponse

log = logging.getLogger("semantica_bridge")
logging.basicConfig(
    level=os.environ.get("SEMANTICA_LOG_LEVEL", "INFO").upper(),
    format="%(asctime)s [semantica-bridge] %(levelname)s %(message)s",
)

app = FastAPI(title="Semantica MCP Bridge", version="0.1.0")

_API_KEY = os.environ.get("SEMANTICA_API_KEY", "")


def _auth_ok(authorization: str) -> bool:
    if not _API_KEY:
        return True
    return authorization == f"Bearer {_API_KEY}"


def _dispatch(req: dict) -> dict | None:
    """Call Semantica's stdio handler (sync — run inside a thread)."""
    from semantica.mcp_server import _handle
    return _handle(req)


@app.get("/healthz")
async def health():
    return {"status": "ok"}


@app.get("/readyz")
async def ready():
    """Confirm the graph singleton has initialised."""
    try:
        from semantica.mcp_server import _get_graph
        _get_graph()
        return {"status": "ready"}
    except Exception as exc:
        return JSONResponse({"status": "error", "detail": str(exc)},
                            status_code=503)


@app.post("/")
async def mcp(authorization: str = "", body: bytes = b""):
    if not _auth_ok(authorization):
        return Response(status_code=401, content="unauthorized")

    try:
        req = json.loads(body)
    except json.JSONDecodeError as exc:
        return JSONResponse(
            {"jsonrpc": "2.0", "id": None,
             "error": {"code": -32700, "message": f"Parse error: {exc}"}},
            status_code=400,
        )

    resp = await asyncio.to_thread(_dispatch, req)

    # Notifications (no id, method starts with notifications/) → 202.
    if resp is None:
        return Response(status_code=202)

    response = JSONResponse(resp)
    if req.get("method") == "initialize":
        response.headers["mcp-session-id"] = f"smc-{uuid.uuid4().hex[:12]}"
    return response
