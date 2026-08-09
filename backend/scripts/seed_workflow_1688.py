"""1688 找货 → 上架 10 款商品：复杂多 Agent 编排播种脚本。

演示完整供应链链路：货源搜寻（1688 同步入库）→ AI 选品（精选 10 款）→
铺货策划（AI listing）→ 人工审批门控 → 批量上架 → 验收核对。

创建内容（全部幂等，按名称存在则更新）：
  1. AgentDef × 5：
     source_sourcing_agent   货源搜寻师（sync_1688 拉货入库）
     product_curator_agent   选品分析师（product.search 精选 10 款）
     listing_planner_agent   铺货策划师（distribution.plan 生成 listing 计划）
     listing_publisher_agent 上架执行员（distribution.approve 批量上架）
     listing_verifier_agent  验收专员（product.search 核对上架数量）
  2. Skill × 1：supply_chain_sop（1688 供应链 SOP）
  3. WorkflowDef × 1：「1688 找货上架编排」9 节点
       n1 货源搜寻师(agent, MCP) → n2 选品分析师(agent, MCP)
         → n3 条件(selected_count >= 10)
           ├─ true  → n4 铺货策划师(agent, MCP) → n5 上架审批门控(approval)
           │          → n6 条件(approved)
           │            ├─ true  → n7 上架执行员(agent, MCP) → n8 验收专员(agent, MCP)
           │            └─ false → n9 终止确认(agent)
           └─ false → n9 终止确认(agent)
  4. --trigger 时触发一次运行

用法：
    python scripts/seed_workflow_1688.py            # 只播种定义
    python scripts/seed_workflow_1688.py --trigger  # 播种后触发一次运行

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

SOURCER = "source_sourcing_agent"
CURATOR = "product_curator_agent"
PLANNER = "listing_planner_agent"
PUBLISHER = "listing_publisher_agent"
VERIFIER = "listing_verifier_agent"
SOP = "supply_chain_sop"
WF_NAME = "1688 找货上架编排"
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
        "name": SOURCER,
        "description": "1688 货源搜寻师：同步 1688 供货源，把 offer 拉取入库"
                       "（AI 选品入库，商品待审批，active=false）",
        "instructions": (
            "你是 1688 货源搜寻师，负责把 1688 供货源的候选商品拉取入库。\n"
            "1. 调用 MCP 工具 channel.sync_1688 拉取并入库 offer，禁止编造数据。\n"
            "2. 分析入库结果（成功/失败条数）。\n"
            "3. 最终输出必须是 JSON："
            '{"synced": bool, "imported_count": int, "summary": str}'
        ),
        "model": "gpt-4o",
        "tools": [],
        "handoffs": [],
    }, "agent")
    upsert(client, "/v1/agents", "/v1/agents", "/v1/agents/{id}", {
        "name": CURATOR,
        "description": "选品分析师：从 1688 已入库候选商品中精选 10 款"
                       "（质量分/价格/毛利综合评估）",
        "instructions": (
            "你是跨境电商选品分析师，从 1688 入库的候选商品中精选 10 款。\n"
            "1. 调用 MCP 工具 product.search（source_channel=1688）获取真实候选列表。\n"
            "2. 按质量分、价格竞争力、毛利空间综合评估，选出 10 款最优商品。\n"
            "3. id 必须完整复制搜索结果中的 id 字段，禁止编造或截断。\n"
            "4. 最终输出必须是 JSON："
            '{"selected": [{"id": str, "name": str}], '
            '"selected_count": int, "rationale": str}'
        ),
        "model": "gpt-4o",
        "tools": [],
        "handoffs": [],
    }, "agent")
    upsert(client, "/v1/agents", "/v1/agents", "/v1/agents/{id}", {
        "name": PLANNER,
        "description": "铺货策划师：为精选商品生成 AI listing 铺货计划"
                       "（产出待审批计划，审批后才上架）",
        "instructions": (
            "你是铺货策划师，为选中的 10 款商品生成铺货计划。\n"
            "1. 调用 MCP 工具 distribution.plan，product_ids 取选中商品 id 数组，"
            "from_source_channel=1688，only_inactive=true。\n"
            "2. 计划产出后记录 run_id 与条目数。\n"
            "3. 最终输出必须是 JSON："
            '{"run_id": str, "items": int, "status": str, "channel": str}'
        ),
        "model": "gpt-4o",
        "tools": [],
        "handoffs": [],
    }, "agent")
    upsert(client, "/v1/agents", "/v1/agents", "/v1/agents/{id}", {
        "name": PUBLISHER,
        "description": "上架执行员：审批通过后执行铺货计划，批量上架到目标渠道",
        "instructions": (
            "你是上架执行员，人工审批已通过，执行铺货计划上架。\n"
            "1. 调用 MCP 工具 distribution.approve，run_id 取铺货计划的 run_id。\n"
            "2. 记录实际上架（published）的商品 id 列表。\n"
            "3. 最终输出必须是 JSON："
            '{"approved": bool, "published": [str], "published_count": int}'
        ),
        "model": "gpt-4o",
        "tools": [],
        "handoffs": [],
    }, "agent")
    upsert(client, "/v1/agents", "/v1/agents", "/v1/agents/{id}", {
        "name": VERIFIER,
        "description": "验收专员：核对 1688 来源商品的上架状态，确认达到 10 款目标",
        "instructions": (
            "你是验收专员，核对本轮 1688 找货上架结果。\n"
            "1. 调用 MCP 工具 product.search（source_channel=1688，limit=30）"
            "获取全部 1688 来源商品。\n"
            "2. 统计总数与已上架（active=true）数量，逐一列出。\n"
            "3. 最终输出必须是 JSON："
            '{"total": int, "active_count": int, "verified": bool, '
            '"detail": [{"name": str, "active": bool}]}'
        ),
        "model": "gpt-4o",
        "tools": [],
        "handoffs": [],
    }, "agent")


def seed_skill(client: httpx.Client) -> None:
    upsert(client, "/v1/skills", "/v1/skills", "/v1/skills/{id}", {
        "name": SOP,
        "description": "1688 供应链 SOP：数据先行、选品标准、审批门控、验收核对",
        "instructions": (
            "# 1688 供应链 SOP\n"
            "1. 数据先行：一律先调用 MCP 工具获取真实数据，禁止编造商品/库存/价格。\n"
            "2. 选品标准：质量分 >= 4.4 优先；售价与成本毛利 >= 40% 优先；"
            "品类不重复。\n"
            "3. 入库规则：1688 同步入库商品 active=false，属待审批状态，"
            "未经审批不得上架。\n"
            "4. 审批门控：铺货计划产出后必须经人工审批，审批通过才可执行上架。\n"
            "5. 验收标准：上架完成后核对 active=true 商品数，必须达到 10 款目标。\n"
            "6. 输出格式：JSON，字段按各自任务要求，id 必须来自工具返回结果。"
        ),
        "enabled": True,
    }, "skill")


def seed_mcp(client: httpx.Client) -> None:
    upsert(client, "/v1/mcp-servers", "/v1/mcp-servers", "/v1/mcp-servers/{id}", {
        "name": MCP_NAME,
        "url": ERP_MCP_URL,
        "headers": {"Authorization": f"Bearer {TOKEN}"},
        "timeout_seconds": 60,
        "enabled": True,
    }, "mcp server")


def seed_workflow(client: httpx.Client) -> str:
    nodes = [
        {"id": "n1", "name": "货源搜寻师", "type": "agent",
         "agent_name": SOURCER,
         "prompt": ("本轮任务：从 1688 供货源找货入库。\n"
                    "调用 channel.sync_1688 同步货源（limit=20），"
                    "然后输出入库结果 JSON。"),
         "skills": [SOP], "mcp": True, "max_turns": 10, "retry": 1,
         "position": {"x": 60, "y": 120}},
        {"id": "n2", "name": "选品分析师", "type": "agent",
         "agent_name": CURATOR,
         "prompt": ("候选货源已入库。请调用 product.search 获取 1688 候选商品"
                    "（source_channel=1688, limit=30），按 SOP 精选 10 款，"
                    "输出 JSON（selected/selected_count/rationale）。"),
         "skills": [SOP], "mcp": True, "max_turns": 10, "retry": 1,
         "position": {"x": 360, "y": 120}},
        {"id": "n3", "name": "候选是否达到 10 款", "type": "condition",
         "expression": "{{n2.output.selected_count}} >= 10",
         "position": {"x": 660, "y": 160}},
        {"id": "n4", "name": "铺货策划师", "type": "agent",
         "agent_name": PLANNER,
         "prompt": ("选品结果如下（JSON）：\n{{n2.output.selected}}\n"
                    "请调用 distribution.plan 生成铺货计划"
                    "（product_ids 取上述 id 数组，from_source_channel=1688），"
                    "输出 JSON（run_id/items/status/channel）。"),
         "skills": [SOP], "mcp": True, "max_turns": 8, "retry": 1,
         "position": {"x": 960, "y": 60}},
        {"id": "n5", "name": "上架审批门控", "type": "approval",
         "title": "1688 找货上架审批",
         "description": ("选品 {{n2.output.selected_count}} 款，铺货计划 "
                         "{{n4.output.items}} 条（run {{n4.output.run_id}}）。"
                         "请审批是否允许上架。"),
         "approvers": [], "timeout_sec": 600,
         "position": {"x": 1260, "y": 60}},
        {"id": "n6", "name": "审批是否通过", "type": "condition",
         "expression": "{{n5.output.approved}}",
         "position": {"x": 1560, "y": 100}},
        {"id": "n7", "name": "上架执行员", "type": "agent",
         "agent_name": PUBLISHER,
         "prompt": ("铺货计划 run_id：{{n4.output.run_id}}（审批已通过）。\n"
                    "调用 distribution.approve 执行上架，输出 JSON"
                    "（approved/published/published_count）。"),
         "skills": [SOP], "mcp": True, "max_turns": 6, "retry": 1,
         "position": {"x": 1860, "y": 40}},
        {"id": "n8", "name": "验收专员", "type": "agent",
         "agent_name": VERIFIER,
         "prompt": ("上架已执行。请调用 product.search 核对 1688 来源商品"
                    "（source_channel=1688, limit=30）的上架状态，"
                    "输出验收 JSON（total/active_count/verified/detail）。"),
         "skills": [SOP], "mcp": True, "max_turns": 8, "retry": 1,
         "position": {"x": 2160, "y": 40}},
        {"id": "n9", "name": "终止确认", "type": "agent",
         "agent_name": CURATOR,
         "prompt": ("流程终止。请说明终止原因（候选不足或审批驳回），"
                    "输出 JSON：{\"terminated\": true, \"reason\": str}"),
         "skills": [SOP], "mcp": False, "max_turns": 4,
         "position": {"x": 660, "y": 340}},
    ]
    edges = [
        {"from": "n1", "to": "n2"},
        {"from": "n2", "to": "n3"},
        {"from": "n3", "to": "n4", "when": "true"},
        {"from": "n4", "to": "n5"},
        {"from": "n5", "to": "n6"},
        {"from": "n6", "to": "n7", "when": "true"},
        {"from": "n7", "to": "n8"},
        {"from": "n3", "to": "n9", "when": "false"},
        {"from": "n6", "to": "n9", "when": "false"},
    ]
    payload = {
        "name": WF_NAME,
        "description": "复杂多 Agent 供应链编排：1688 找货 → AI 选品 10 款 → "
                       "AI 铺货计划 → 人工审批 → 批量上架 → 验收核对。",
        "nodes": nodes, "edges": edges, "enabled": True,
    }
    return upsert(client, "/v1/workflows", "/v1/workflows",
                  "/v1/workflows/{id}", payload, "workflow")


def trigger_run(client: httpx.Client, wf_id: str) -> None:
    r = req(client, "POST", f"/v1/workflows/{wf_id}/runs",
            json={"payload": {"source": "seed-1688"}})
    print(f"triggered run: {r.json()['run_id']}")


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
