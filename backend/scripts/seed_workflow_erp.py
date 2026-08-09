"""ERP 示例编排播种：MCP 接入 + 业务 SOP Skill + 多 Agent 补货决策编排。

演示核心设计：agent 通过 MCP 处理业务（查库存/补货建议/采购跟踪），
skill 作为业务 SOP 注入 system prompt 指导 agent 决策。

创建内容（全部幂等，按名称存在则更新）：
  1. AgentDef × 2：erp_replenishment_analyst（补货分析专员）/
                   erp_purchase_reviewer（采购复核员）
  2. Skill × 1：erp_replenishment_sop（补货业务 SOP）
  3. McpServerDef × 1：erp-mcp → http://127.0.0.1:8040/mcp
                       （headers 携带平台 Bearer JWT，服务端 RLS 租户隔离）
  4. WorkflowDef × 1：「ERP 补货决策编排」
       n1 补货分析专员(agent, MCP+Skill) → n2 条件(urgent>0)
         ├─ true  → n3 补货建议(tool: mcp.erp-mcp.replenishment.suggest)
         │          → n4 采购复核员(agent, 生成采购计划)
         └─ false → n5 库存充足确认(agent)
  5. --trigger 时触发一次运行（payload 支持 keyword 过滤）

用法：
    python scripts/seed_workflow_erp.py            # 只播种定义
    python scripts/seed_workflow_erp.py --trigger  # 播种后触发一次运行

环境变量：
    WF_BASE_URL     平台 API 地址，默认 http://127.0.0.1:8000
    WF_ERP_URL      ERP MCP 端点，默认 http://127.0.0.1:8040/mcp
    PLATFORM_TOKEN  已登录 access token（有则跳过登录）
    PLATFORM_EMAIL / PLATFORM_PASSWORD  平台管理员账密
"""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import httpx  # noqa: E402

BASE_URL = os.environ.get("WF_BASE_URL", "http://127.0.0.1:8000").rstrip("/")
ERP_MCP_URL = os.environ.get("WF_ERP_URL", "http://127.0.0.1:8040/mcp")
TOKEN = os.environ.get("PLATFORM_TOKEN", "")
EMAIL = os.environ.get("PLATFORM_EMAIL", "")
PASSWORD = os.environ.get("PLATFORM_PASSWORD", "")
TRIGGER = "--trigger" in sys.argv

ANALYST = "erp_replenishment_analyst"
REVIEWER = "erp_purchase_reviewer"
SOP = "erp_replenishment_sop"
WF_NAME = "ERP 补货决策编排"
MCP_NAME = "erp-mcp"


def req(client: httpx.Client, method: str, path: str, **kw) -> httpx.Response:
    headers = kw.pop("headers", {})
    if TOKEN:
        headers["Authorization"] = f"Bearer {TOKEN}"
    r = client.request(method, f"{BASE_URL}{path}", headers=headers, **kw)
    if r.status_code >= 400:
        raise SystemExit(f"{method} {path} failed: {r.status_code} {r.text}")
    return r


def login(client: httpx.Client) -> None:
    global TOKEN
    if TOKEN:
        return
    if not EMAIL or not PASSWORD:
        raise SystemExit("需要 PLATFORM_TOKEN 或 PLATFORM_EMAIL/PLATFORM_PASSWORD")
    r = req(client, "POST", "/v1/auth/login",
            json={"email": EMAIL, "password": PASSWORD})
    TOKEN = r.json().get("access_token")
    if not TOKEN:
        raise SystemExit(f"login failed: {r.text}")


def upsert(client: httpx.Client, list_path: str, create_path: str,
           put_fmt: str, payload: dict, label: str) -> str:
    """按 name 幂等：存在则 PUT 更新，否则 POST 创建。返回对象 id。"""
    rows = req(client, "GET", list_path).json()
    hit = next((x for x in rows if x.get("name") == payload["name"]), None)
    if hit:
        req(client, "PUT", put_fmt.format(id=hit["id"]), json=payload)
        print(f"updated {label}: {payload['name']} ({hit['id']})")
        return hit["id"]
    r = req(client, "POST", create_path, json=payload)
    print(f"created {label}: {payload['name']} ({r.json()['id']})")
    return r.json()["id"]


def seed_agents(client: httpx.Client) -> None:
    upsert(client, "/v1/agents", "/v1/agents", "/v1/agents/{id}", {
        "name": ANALYST,
        "description": "跨境电商补货分析专员：通过 MCP 读取 ERP 库存与销量，"
                       "按 SOP 判定缺货风险并给出补货依据",
        "instructions": (
            "你是跨境电商补货分析专员。\n"
            "1. 必须调用 MCP 工具（如 inventory.get_available、"
            "replenishment.suggest）获取真实数据，禁止编造库存或销量数字。\n"
            "2. 依据业务 SOP 判定紧急度，只做分析决策，不执行任何写操作。\n"
            "3. 最终输出必须是 JSON："
            '{"urgent_count": int, "need_replenish": bool, "summary": str}'
        ),
        "model": "gpt-4o",
        "tools": [],
        "handoffs": [],
    }, "agent")
    upsert(client, "/v1/agents", "/v1/agents", "/v1/agents/{id}", {
        "name": REVIEWER,
        "description": "采购复核员：把补货建议复核为可执行采购计划",
        "instructions": (
            "你是采购复核员。收到补货建议后：\n"
            "1. 复核紧急度与建议量的合理性（结合 SOP）。\n"
            "2. 输出 JSON 采购计划："
            '{"plan": [{"product_id": str, "name": str, '
            '"suggest_qty": int, "urgency": str}], "note": str}'
        ),
        "model": "gpt-4o",
        "tools": [],
        "handoffs": [],
    }, "agent")


def seed_skill(client: httpx.Client) -> None:
    upsert(client, "/v1/skills", "/v1/skills", "/v1/skills/{id}", {
        "name": SOP,
        "description": "ERP 补货业务 SOP：数据先行、紧急度判定、建议量计算",
        "instructions": (
            "# ERP 补货业务 SOP\n"
            "1. 数据先行：先调用 MCP 工具获取真实库存/销量/在途数据，禁止猜测。\n"
            "2. 紧急度判定：可用库存 <= 安全库存且近30日有销量 → urgent；"
            "低于再订货点 → soon；否则 ok。\n"
            "3. 建议量：近30日均销量 × 补货窗口天数 − 现有库存 − 在途量，"
            "向上取整到 MOQ 倍数。\n"
            "4. 输出格式：JSON，包含 urgent_count / need_replenish / summary。\n"
            "5. 只读原则：本 SOP 只做分析与决策，写操作（发布/下单/调库存）"
            "必须走 ERP 审批流。"
        ),
        "enabled": True,
    }, "skill")


def seed_mcp(client: httpx.Client) -> None:
    upsert(client, "/v1/mcp-servers", "/v1/mcp-servers", "/v1/mcp-servers/{id}", {
        "name": MCP_NAME,
        "url": ERP_MCP_URL,
        "headers": {"Authorization": f"Bearer {TOKEN}"},
        "timeout_seconds": 30,
        "enabled": True,
    }, "mcp server")


def seed_workflow(client: httpx.Client) -> str:
    nodes = [
        {"id": "n1", "name": "补货分析专员", "type": "agent",
         "agent_name": ANALYST,
         "prompt": ("商品关键字：{{trigger.keyword}}（可为空，空则分析全店）。\n"
                    "请使用 MCP 工具查询库存与补货建议，"
                    "输出 JSON（urgent_count/need_replenish/summary）。"),
         "skills": [SOP], "mcp": True, "max_turns": 8, "retry": 1,
         "position": {"x": 60, "y": 120}},
        {"id": "n2", "name": "是否需要补货", "type": "condition",
         "expression": "{{n1.output.urgent_count}} > 0",
         "position": {"x": 360, "y": 160}},
        {"id": "n3", "name": "生成补货建议", "type": "tool",
         "tool_name": f"mcp.{MCP_NAME}.replenishment.suggest",
         "args": {}, "retry": 1,
         "position": {"x": 660, "y": 60}},
        {"id": "n4", "name": "采购复核员", "type": "agent",
         "agent_name": REVIEWER,
         "prompt": ("补货建议如下：\n{{n3.output}}\n"
                    "请复核并输出采购计划 JSON。"),
         "skills": [SOP], "mcp": False, "max_turns": 6, "retry": 1,
         "position": {"x": 960, "y": 60}},
        {"id": "n5", "name": "库存充足确认", "type": "agent",
         "agent_name": ANALYST,
         "prompt": ("无需补货。请基于 {{n1.output.summary}} "
                    "输出一句话库存确认结论 JSON："
                    '{"conclusion": str}'),
         "skills": [SOP], "mcp": False, "max_turns": 4,
         "position": {"x": 660, "y": 300}},
    ]
    edges = [
        {"from": "n1", "to": "n2"},
        {"from": "n2", "to": "n3", "when": "true"},
        {"from": "n3", "to": "n4"},
        {"from": "n2", "to": "n5", "when": "false"},
    ]
    payload = {
        "name": WF_NAME,
        "description": "示例：补货分析 Agent 经 MCP 查真实库存，按 SOP 判定；"
                       "需要补货则生成建议并复核为采购计划，否则输出库存确认。",
        "nodes": nodes, "edges": edges, "enabled": True,
    }
    return upsert(client, "/v1/workflows", "/v1/workflows",
                  "/v1/workflows/{id}", payload, "workflow")


def trigger_run(client: httpx.Client, wf_id: str) -> None:
    payload = {"keyword": "螺丝"}  # 示例：只分析螺丝类商品（可改为空串全店）
    r = req(client, "POST", f"/v1/workflows/{wf_id}/runs",
            json={"payload": payload})
    print(f"triggered run: {r.json()['run_id']} (keyword={payload['keyword']!r})")


def main() -> None:
    client = httpx.Client(timeout=60)
    login(client)
    seed_agents(client)
    seed_skill(client)
    seed_mcp(client)
    wf_id = seed_workflow(client)
    if TRIGGER:
        trigger_run(client, wf_id)
    print("done.")


if __name__ == "__main__":
    main()
