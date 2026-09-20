"""Register the Semantica MCP service for one tenant.

Semantica's native MCP server is stdio-only; the ``semantica`` Docker
service (``thor/semantica_bridge/``) wraps it over HTTP so Thor's existing
:class:`~thor.llm_runtime.mcp_client.McpClient` can reach it.  This script
registers that bridge endpoint against the tenant's ``McpServerDef`` table
and creates a least-privilege ``AgentServiceAccount`` whose signed
assertion the runtime sends on each call.

The account ID stored in ``McpServerDef.headers`` is a *reference*, not a
secret — Thor's ``_runtime_headers`` resolves it to a short-lived signed
JWT at invocation time and the business service rechecks account activity.
No plaintext token is ever stored.

Run inside the Compose network or from a trusted host:

    PLATFORM_TOKEN=... python thor/scripts/seed_semantica_mcp.py

If the service account already exists the script reuses its non-secret ID.
An inactive or revoked account is a deliberate stop: create a replacement
through the owner/admin API rather than silently restoring its access.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT))

BASE_URL = os.environ.get("WF_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
TOKEN = os.environ.get("PLATFORM_TOKEN", "")
SEMANTICA_MCP_URL = os.environ.get(
    "SEMANTICA_MCP_URL", "http://semantica:8000")

ACCOUNT_NAME = "semantica-retrieval"
SERVER_NAME = "semantica"
SCOPES = ["memory:read"]

# Semantica tools the SemanticaContextStrategy calls at assemble time.
# Listing them here documents the contract between the strategy and the
# MCP service; the runtime discovers the full tool list via tools/list.
RETRIEVAL_TOOLS = ["find_precedents", "query_decisions", "query_graph"]


def request(client: httpx.Client, method: str, path: str, **kwargs) -> dict:
    if not TOKEN:
        raise SystemExit("需要 PLATFORM_TOKEN（owner/admin access token）")
    headers = dict(kwargs.pop("headers", {}) or {})
    headers["Authorization"] = f"Bearer {TOKEN}"
    response = client.request(method, f"{BASE_URL}{path}", headers=headers,
                              **kwargs)
    if response.status_code >= 400:
        raise SystemExit(
            f"{method} {path} failed: {response.status_code} {response.text}")
    return response.json() if response.content else {}


def upsert(client: httpx.Client, *, list_path: str, create_path: str,
           update_path: str, payload: dict, label: str) -> str:
    rows = request(client, "GET", list_path)
    hit = next((row for row in rows if row.get("name") == payload["name"]),
               None)
    if hit:
        request(client, "PUT", update_path.format(id=hit["id"]), json=payload)
        print(f"updated {label}: {payload['name']}")
        return str(hit["id"])
    result = request(client, "POST", create_path, json=payload)
    print(f"created {label}: {payload['name']}")
    return str(result["id"])


def ensure_agent_account(client: httpx.Client) -> str:
    accounts = request(client, "GET", "/v1/admin/agent-accounts")
    existing = next(
        (row for row in accounts if row.get("name") == ACCOUNT_NAME), None)
    if existing:
        if not existing.get("active"):
            raise SystemExit(
                f"agent account {ACCOUNT_NAME!r} is inactive; create a "
                "replacement through the owner/admin API before enabling "
                "Semantica MCP again")
        return str(existing["id"])
    result = request(client, "POST", "/v1/admin/agent-accounts", json={
        "name": ACCOUNT_NAME,
        "role": "operator",
        "scopes": SCOPES,
    })
    account_id = str(result.get("id") or "")
    if not account_id:
        raise SystemExit("agent account was created but did not return an id")
    print("created revocable semantica retrieval service account")
    return account_id


def seed_mcp_server(client: httpx.Client, agent_account_id: str) -> str:
    return upsert(
        client,
        list_path="/v1/mcp-servers",
        create_path="/v1/mcp-servers",
        update_path="/v1/mcp-servers/{id}",
        label="MCP server",
        payload={
            "name": SERVER_NAME,
            "url": SEMANTICA_MCP_URL,
            # The runtime resolves this account ID to a signed assertion
            # per call; no secret is persisted in this row.
            "headers": {"X-MAP-MCP-Agent-ID": agent_account_id},
            "timeout_seconds": 30,
            "enabled": True,
        },
    )


def verify_tools(client: httpx.Client) -> None:
    """Confirm the bridge is reachable and exposes the expected tools."""
    import json as _json
    tools_resp = request(
        client, "POST", "/v1/mcp-servers/tools",
        json={"server": SERVER_NAME, "method": "tools/list"})
    tools = tools_resp.get("tools") or []
    names = {t.get("name") for t in tools}
    missing = [t for t in RETRIEVAL_TOOLS if t not in names]
    if missing:
        print(f"WARNING: semantica bridge is missing tools: {missing}")
    else:
        print(f"semantica bridge verified: {len(tools)} tools, "
              f"retrieval tools {RETRIEVAL_TOOLS} all present")


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Register the Semantica MCP service for a tenant")
    parser.add_argument("--verify", action="store_true",
                        help="after seeding, call tools/list on the bridge")
    args = parser.parse_args()

    with httpx.Client(timeout=60) as client:
        account_id = ensure_agent_account(client)
        seed_mcp_server(client, account_id)
        if args.verify:
            verify_tools(client)
    print("semantica MCP integration is ready")


if __name__ == "__main__":
    main()
