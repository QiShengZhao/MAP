"""Register the persistent commerce-operator MCP connection for one tenant.

The script creates a least-privilege AgentServiceAccount once, registers the
Shop and ERP MCP endpoints against that account, and seeds a read-only daily
operating-brief Agent/workflow.  It never stores or prints a plaintext token:
the MCP runtime signs a short-lived assertion for the configured account at
each call and the business service rechecks account activity in real time.

Run inside the Compose network or from a trusted host with an owner/admin
access token:

    PLATFORM_TOKEN=... python MAPstore/scripts/seed_commerce_operator_mcp.py
    PLATFORM_TOKEN=... python MAPstore/scripts/seed_commerce_operator_mcp.py --trigger

If the service account already exists, the script reuses its non-secret ID.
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
SHOP_MCP_URL = os.environ.get("SHOP_MCP_URL", "http://shop-order:8000/mcp")
ERP_MCP_URL = os.environ.get("ERP_MCP_URL", "http://shop-erp:8000/mcp")
MODEL = os.environ.get("COMMERCE_OPERATOR_MODEL", "gpt-4o")

ACCOUNT_NAME = "commerce-operator-mcp"
SHOP_SERVER = "shop-mcp"
ERP_SERVER = "erp-mcp"
AGENT_NAME = "commerce_operator"
SOP_NAME = "commerce_operations_sop"
WORKFLOW_NAME = "商城日常运营巡检"
SCOPES = [
    # Both default commerce MCP servers are intentionally read-only.  Keep
    # the service account least-privilege even if an older account exists.
    "commerce:read", "erp:read",
]


def request(client: httpx.Client, method: str, path: str, **kwargs) -> dict:
    if not TOKEN:
        raise SystemExit("需要 PLATFORM_TOKEN（owner/admin access token）")
    headers = dict(kwargs.pop("headers", {}) or {})
    headers["Authorization"] = f"Bearer {TOKEN}"
    response = client.request(method, f"{BASE_URL}{path}", headers=headers,
                              **kwargs)
    if response.status_code >= 400:
        raise SystemExit(f"{method} {path} failed: {response.status_code} {response.text}")
    return response.json() if response.content else {}


def upsert(client: httpx.Client, *, list_path: str, create_path: str,
           update_path: str, payload: dict, label: str) -> str:
    rows = request(client, "GET", list_path)
    hit = next((row for row in rows if row.get("name") == payload["name"]), None)
    if hit:
        request(client, "PUT", update_path.format(id=hit["id"]), json=payload)
        print(f"updated {label}: {payload['name']}")
        return str(hit["id"])
    result = request(client, "POST", create_path, json=payload)
    print(f"created {label}: {payload['name']}")
    return str(result["id"])


def ensure_agent_account(client: httpx.Client) -> str:
    accounts = request(client, "GET", "/v1/admin/agent-accounts")
    existing = next((row for row in accounts if row.get("name") == ACCOUNT_NAME), None)
    if existing:
        if not existing.get("active"):
            raise SystemExit(
                f"agent account {ACCOUNT_NAME!r} is inactive; create a replacement "
                "through the owner/admin API before enabling MCP again")
        return str(existing["id"])
    result = request(client, "POST", "/v1/admin/agent-accounts", json={
        "name": ACCOUNT_NAME,
        "role": "operator",
        "scopes": SCOPES,
    })
    account_id = str(result.get("id") or "")
    if not account_id:
        raise SystemExit("agent account was created but did not return an id")
    print("created revocable commerce MCP service account")
    return account_id


def seed_mcp_servers(client: httpx.Client, agent_account_id: str) -> None:
    for name, url in ((SHOP_SERVER, SHOP_MCP_URL), (ERP_SERVER, ERP_MCP_URL)):
        upsert(client, list_path="/v1/mcp-servers", create_path="/v1/mcp-servers",
               update_path="/v1/mcp-servers/{id}", label="MCP server", payload={
                   "name": name,
                   "url": url,
                   "headers": {"X-MAP-MCP-Agent-ID": agent_account_id},
                   "timeout_seconds": 30,
                   "enabled": True,
               })


def seed_agent_and_workflow(client: httpx.Client) -> str:
    upsert(client, list_path="/v1/agents", create_path="/v1/agents",
           update_path="/v1/agents/{id}", label="agent", payload={
               "name": AGENT_NAME,
               "description": "商城经营负责人：基于真实 Shop / ERP MCP 数据处理"
                              "订单、履约异常、退款待办和补货风险。",
               "instructions": (
               "你是商城经营负责人。所有数字、订单和库存结论必须先调用 Shop 或 ERP "
                   "MCP 获取真实数据，禁止编造。日常巡检只读并输出 JSON；需要发货、退款或"
                   "上架时，只能列明订单/金额/原因并交由电商权威界面处理，不能调用或假设"
                   "存在写 MCP。不得尝试扩大服务账号 scope 或读取未脱敏买家数据。"
               ),
               "model": MODEL,
               "tools": [],
               "handoffs": [],
           })
    upsert(client, list_path="/v1/skills", create_path="/v1/skills",
           update_path="/v1/skills/{id}", label="skill", payload={
               "name": SOP_NAME,
               "description": "商城负责人 SOP：真实数据、异常优先、资金和库存审批。",
               "instructions": (
                   "# 商城经营 SOP\n"
                   "1. 每次先读 operations.overview、退款待办、履约异常，再读 ERP 库存/补货。\n"
                   "2. 按资金、履约、库存、增长四类输出，金额统一使用分并附币种。\n"
                   "3. 日常报告只读；退款、发货、铺货都是高风险操作，只列明影响并转交"
                   "电商权威审批界面，不能经 MCP 执行。\n"
                   "4. 输出 JSON：{summary, priorities, approvals_needed, data_sources}。"
               ),
               "enabled": True,
           })
    # The operating data collection is deterministic rather than left to
    # model tool-choice.  This makes every scheduled brief auditable: each
    # required read executes before the model receives a summarisation task.
    # The final agent node deliberately has no MCP schemas, so it cannot turn
    # a daily brief into an unapproved operational action.
    nodes = [
        {
            "id": "shop_overview", "name": "读取商城总览", "type": "tool",
            "tool_name": "mcp.shop-mcp.operations.overview",
            "args": {"days": 30}, "retry": 1,
            "position": {"x": 80, "y": 120},
        },
        {
            "id": "pending_refunds", "name": "读取待处理退款", "type": "tool",
            "tool_name": "mcp.shop-mcp.refunds.list_pending",
            "args": {"limit": 50}, "retry": 1,
            "position": {"x": 320, "y": 120},
        },
        {
            "id": "fulfillment_exceptions", "name": "读取履约异常", "type": "tool",
            "tool_name": "mcp.shop-mcp.fulfillment.list_exceptions",
            "args": {"limit": 50}, "retry": 1,
            "position": {"x": 560, "y": 120},
        },
        {
            "id": "inventory", "name": "读取可用库存", "type": "tool",
            "tool_name": "mcp.erp-mcp.inventory.get_available",
            "args": {"low_stock_only": True}, "retry": 1,
            "position": {"x": 800, "y": 120},
        },
        {
            "id": "replenishment", "name": "读取补货建议", "type": "tool",
            "tool_name": "mcp.erp-mcp.replenishment.suggest",
            "args": {}, "retry": 1,
            "position": {"x": 1040, "y": 120},
        },
        {
            "id": "daily_ops", "name": "商城负责人简报", "type": "agent",
            "agent_name": AGENT_NAME,
            "prompt": (
                "基于已完成的商城总览、待处理退款、履约异常、可用库存和补货建议，"
                "输出 SOP 规定的 JSON 经营简报。只总结已有输入，不调用工具、不编造数据，"
                "不得建议或执行退款、发货、上架等写操作。"
            ),
            "skills": [SOP_NAME], "mcp": False, "max_turns": 3, "retry": 1,
            "position": {"x": 1280, "y": 120},
        },
    ]
    edges = [
        {"from": "shop_overview", "to": "pending_refunds"},
        {"from": "pending_refunds", "to": "fulfillment_exceptions"},
        {"from": "fulfillment_exceptions", "to": "inventory"},
        {"from": "inventory", "to": "replenishment"},
        {"from": "replenishment", "to": "daily_ops"},
    ]
    return upsert(client, list_path="/v1/workflows", create_path="/v1/workflows",
                  update_path="/v1/workflows/{id}", label="workflow", payload={
                      "name": WORKFLOW_NAME,
                      "description": "商城负责人通过 Shop / ERP MCP 读取真实经营数据，"
                                     "产出异常优先的日常运营简报。",
                      "nodes": nodes, "edges": edges, "enabled": True,
                  })


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--trigger", action="store_true",
                        help="播种完成后触发一次只读日常巡检")
    args = parser.parse_args()
    with httpx.Client(timeout=60) as client:
        agent_account_id = ensure_agent_account(client)
        seed_mcp_servers(client, agent_account_id)
        workflow_id = seed_agent_and_workflow(client)
        if args.trigger:
            response = request(client, "POST", f"/v1/workflows/{workflow_id}/runs",
                               json={"payload": {"source": "mcp-bootstrap"}})
            print(f"triggered workflow: {response.get('run_id', '')}")
    print("commerce MCP integration is ready")


if __name__ == "__main__":
    main()
