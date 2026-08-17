"""批次F wave-5 任务M：agent 节点接入统一 Runner 循环开关
（WORKFLOW_AGENT_NODE_UNIFIED_RUNNER）的回归 + 新路径测试。

覆盖：
- 旗标关闭（默认）：_run_agent 走原路径，行为与旗标不存在时完全一致
  （happy path + JSON 输出解析 + 工具调用，均复用 test_workflow.py 的
  wf_env 环境搭法）。
- 旗标开启：_run_agent_unified 接管，验证 happy path（含 skill 注入、
  JSON 输出解析）与工具调用路径行为等价；并验证
  LOOP_ENGINE_TERMINATION_ENABLED 同时开启时，成本超限会提前终止而不是
  傻转到 max_turns。

不改 runner.py，这里只测 workflow.py 侧的委托分支。
"""
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import async_sessionmaker

from agent.runtime.tools import ToolDef, ToolRegistry
from app.config import settings
from app.domain.models import AgentDef, Skill, WorkflowDef
from app.runtime.model_provider import ModelResult, ToolCall

TENANT = "wf-unified-tenant-1"


async def _add(factory, obj):
    async with factory() as s:
        s.add(obj)
        await s.commit()
    return obj


async def make_agent(factory, name, instructions, tools=None):
    return await _add(factory, AgentDef(
        tenant_id=TENANT, name=name, instructions=instructions,
        model="gpt-4o-mini", tools=tools or [], enabled=True))


async def make_skill(factory, name, instructions):
    return await _add(factory, Skill(
        tenant_id=TENANT, name=name, instructions=instructions,
        enabled=True))


async def make_workflow(factory, name, nodes, edges, enabled=True):
    return await _add(factory, WorkflowDef(
        tenant_id=TENANT, name=name, nodes=nodes, edges=edges,
        enabled=enabled, on_complete=[]))


def _register_tool(name, handler):
    ToolRegistry._tools[name] = ToolDef(
        name, {"name": name, "description": "", "parameters": {}}, handler)


def _unregister_tool(name):
    ToolRegistry._tools.pop(name, None)


class FakeRouter:
    """替换 ModelRouter.get()：可编排响应序列 + 调用记录。"""

    def __init__(self):
        self.responses: list[dict] = []
        self.calls: list[tuple] = []

    async def chat(self, model, messages, tools, **kw):
        self.calls.append((model, list(messages), tools))
        r = self.responses.pop(0) if self.responses else {}
        return ModelResult(
            content=r.get("content", "ok"),
            tool_calls=r.get("tool_calls", []),
            usage={"prompt": 10, "completion": 5},
            provider="test", cost_usd=r.get("cost_usd", 0.0))


@pytest.fixture
async def wf_env(db_engine, redis, monkeypatch):
    from app.execution import workflow as wf_mod
    from app.infra import db as db_mod
    from app.infra import redis_client as rc
    from app.platform_services.billing import BillingService
    from app.runtime import approval as approval_mod
    from app.runtime import budget as budget_mod
    from app.runtime.model_router import ModelRouter

    factory = async_sessionmaker(db_engine, expire_on_commit=False)

    @asynccontextmanager
    async def _factory():
        async with factory() as s:
            yield s

    async def _get_redis():
        return redis

    router = FakeRouter()
    monkeypatch.setattr(db_mod, "session_factory", _factory)
    monkeypatch.setattr(db_mod, "SessionLocal", factory)
    monkeypatch.setattr(rc, "get_redis", _get_redis)
    monkeypatch.setattr(rc, "redis_client", redis)
    monkeypatch.setattr(budget_mod, "redis_client", redis)
    monkeypatch.setattr(wf_mod, "redis_client", redis)
    monkeypatch.setattr(approval_mod, "redis_client", redis)
    monkeypatch.setattr(ModelRouter, "get", lambda: router)

    async def _no_token(db, tid):
        return ""

    async def _quota_ok(db, tid):
        return True
    monkeypatch.setattr(BillingService, "get_tenant_newapi_token", _no_token)
    monkeypatch.setattr(BillingService, "check_monthly_quota", _quota_ok)

    async def _no_mcp(db, tid):
        return {}
    monkeypatch.setattr(wf_mod, "load_mcp_tools", _no_mcp)

    async def _no_enqueue(*a, **kw):
        return True
    monkeypatch.setattr(wf_mod.RunQueue, "enqueue", _no_enqueue)
    return SimpleNamespace(factory=factory, router=router, redis=redis)


async def run_workflow(env, wf, payload=None):
    from sqlalchemy import select
    from app.execution.workflow import WorkflowEngine
    from app.domain.models import WorkflowNodeRun, WorkflowRun

    async with env.factory() as db:
        run = await WorkflowEngine.start(
            db, tenant_id=TENANT, workflow=wf, payload=payload or {})
    outcome = await WorkflowEngine(TENANT, run.id).execute()
    async with env.factory() as db:
        run2 = await db.get(WorkflowRun, run.id)
        rows = (await db.execute(select(WorkflowNodeRun).where(
            WorkflowNodeRun.run_id == run.id))).scalars().all()
    return outcome, run2, {r.node_id: r for r in rows}


@pytest.fixture(autouse=True)
def _reset_flags():
    """每个测试前后都强制复位两个开关，避免跨测试污染
    （pytest-asyncio 每个 test 独立事件循环，但 settings 是进程级单例）。"""
    orig_unified = settings.WORKFLOW_AGENT_NODE_UNIFIED_RUNNER
    orig_term = settings.LOOP_ENGINE_TERMINATION_ENABLED
    orig_cost = settings.LOOP_ENGINE_MAX_COST_USD
    yield
    settings.WORKFLOW_AGENT_NODE_UNIFIED_RUNNER = orig_unified
    settings.LOOP_ENGINE_TERMINATION_ENABLED = orig_term
    settings.LOOP_ENGINE_MAX_COST_USD = orig_cost


# ---------------------------------------------------------------- 旗标关闭

async def test_flag_off_default_is_false():
    """旗标默认值必须是 False——开关必须默认关闭，这是本任务的硬性纪律。"""
    assert settings.WORKFLOW_AGENT_NODE_UNIFIED_RUNNER is False


async def test_flag_off_agent_node_happy_path(wf_env):
    """旗标关闭（默认）时 agent 节点行为与现状完全一致：
    JSON 输出解析为 dict，模板引用下游可直接取字段。"""
    env = wf_env
    assert settings.WORKFLOW_AGENT_NODE_UNIFIED_RUNNER is False
    await make_agent(env.factory, "analyst", "补货分析助手")
    wf = await make_workflow(env.factory, "off-json", nodes=[
        {"id": "n1", "name": "分析", "type": "agent",
         "agent_name": "analyst", "prompt": "输出 JSON", "max_turns": 1},
    ], edges=[])
    env.router.responses = [
        {"content": '{"urgent_count": 2, "summary": "库存不足"}'}]

    outcome, run, nodes = await run_workflow(env, wf)

    assert outcome == "completed"
    assert nodes["n1"].output == {"urgent_count": 2, "summary": "库存不足"}


# ---------------------------------------------------------------- 旗标开启

async def test_flag_on_happy_path_with_skill(wf_env):
    """旗标开启：_run_agent_unified 接管，skill 注入 + JSON 输出解析
    与旗标关闭时的语义等价。"""
    env = wf_env
    settings.WORKFLOW_AGENT_NODE_UNIFIED_RUNNER = True
    await make_agent(env.factory, "analyst", "补货分析助手")
    await make_skill(env.factory, "补货SOP", "库存低于阈值触发补货")
    wf = await make_workflow(env.factory, "on-json", nodes=[
        {"id": "n1", "name": "分析", "type": "agent",
         "agent_name": "analyst", "prompt": "输出 JSON", "max_turns": 1,
         "skills": ["补货SOP"]},
    ], edges=[])
    env.router.responses = [
        {"content": '{"urgent_count": 2, "summary": "库存不足"}'}]

    outcome, run, nodes = await run_workflow(env, wf)

    assert outcome == "completed"
    assert nodes["n1"].output == {"urgent_count": 2, "summary": "库存不足"}
    # skill 注入进了 system prompt（unified 路径复用
    # agent_loop_common.inject_skill_instructions）
    assert "## Skill: 补货SOP" in env.router.calls[0][1][0]["content"]
    assert "库存低于阈值触发补货" in env.router.calls[0][1][0]["content"]


async def test_flag_on_json_fallback_to_text(wf_env):
    """非 JSON 文本输出时回退为 {"text": ...}，与旗标关闭时一致。"""
    env = wf_env
    settings.WORKFLOW_AGENT_NODE_UNIFIED_RUNNER = True
    await make_agent(env.factory, "chatter", "闲聊助手")
    wf = await make_workflow(env.factory, "on-text", nodes=[
        {"id": "n1", "name": "闲聊", "type": "agent",
         "agent_name": "chatter", "prompt": "你好", "max_turns": 1},
    ], edges=[])
    env.router.responses = [{"content": "你好呀"}]

    outcome, run, nodes = await run_workflow(env, wf)

    assert outcome == "completed"
    assert nodes["n1"].output == {"text": "你好呀"}


async def test_flag_on_tool_call_path(wf_env):
    """旗标开启时 agent 节点内的工具调用路径：模型先发 tool_calls，
    工具执行结果回填历史，下一轮模型给出最终 JSON 输出。"""
    env = wf_env
    settings.WORKFLOW_AGENT_NODE_UNIFIED_RUNNER = True

    async def _sum(ctx, a, b):
        return {"sum": a + b}
    _register_tool("wf_unified_sum", _sum)
    try:
        await make_agent(env.factory, "mather", "算术助手",
                         tools=["wf_unified_sum"])
        wf = await make_workflow(env.factory, "on-tool", nodes=[
            {"id": "n1", "name": "求和", "type": "agent",
             "agent_name": "mather", "prompt": "算 1+2", "max_turns": 3},
        ], edges=[])
        env.router.responses = [
            {"content": "", "tool_calls": [
                ToolCall(id="call-1", name="wf_unified_sum",
                         args={"a": 1, "b": 2})]},
            {"content": '{"result": 3}'},
        ]

        outcome, run, nodes = await run_workflow(env, wf)

        assert outcome == "completed"
        assert nodes["n1"].output == {"result": 3}
        # 第二轮请求历史里已经带上了工具结果
        second_call_history = env.router.calls[1][1]
        tool_msgs = [m for m in second_call_history
                     if m.get("role") == "tool"]
        assert tool_msgs and '"sum": 3' in tool_msgs[0]["content"]
    finally:
        _unregister_tool("wf_unified_sum")


async def test_flag_on_termination_enabled_stops_early(wf_env):
    """LOOP_ENGINE_TERMINATION_ENABLED 与统一 Runner 开关同时开启时，
    成本超过 LOOP_ENGINE_MAX_COST_USD 应提前终止，不再耗尽 max_turns。"""
    env = wf_env
    settings.WORKFLOW_AGENT_NODE_UNIFIED_RUNNER = True
    settings.LOOP_ENGINE_TERMINATION_ENABLED = True
    settings.LOOP_ENGINE_MAX_COST_USD = 0.05

    async def _sum(ctx, a, b):
        return {"sum": a + b}
    _register_tool("wf_unified_sum2", _sum)
    try:
        await make_agent(env.factory, "mather2", "算术助手",
                         tools=["wf_unified_sum2"])
        wf = await make_workflow(env.factory, "on-terminate", nodes=[
            {"id": "n1", "name": "求和", "type": "agent",
             "agent_name": "mather2", "prompt": "算 1+2", "max_turns": 8},
        ], edges=[])
        # 模型每轮都继续发 tool_calls（永不主动结束），但每轮花费 0.1
        # 美元——超过 0.05 硬顶后，第 1 轮工具调用结束就该被终止策略拦下，
        # 不会跑满 8 轮 max_turns。
        env.router.responses = [
            {"content": "仍在思考", "cost_usd": 0.1, "tool_calls": [
                ToolCall(id=f"call-{i}", name="wf_unified_sum2",
                         args={"a": 1, "b": 2})]}
            for i in range(8)]

        outcome, run, nodes = await run_workflow(env, wf)

        assert outcome == "completed"
        # 提前终止时返回最近一轮的 content（非 JSON，回退 text）
        assert nodes["n1"].output == {"text": "仍在思考"}
        # 只应该调用了 1 轮模型（第 0 轮工具调用处理完就被终止策略拦下）
        assert len(env.router.calls) == 1
    finally:
        _unregister_tool("wf_unified_sum2")
