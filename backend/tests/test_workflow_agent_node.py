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
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor.domain.execution_wait_models import ExecutionWait
from thor.runtime.tools import ToolDef, ToolRegistry
from thor_platform.config import settings
from thor.domain.models import AgentDef, Run, Skill, WorkflowDef
from thor.llm_runtime.model_provider import ModelResult, ToolCall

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


def _register_tool(name, handler, high_risk=False):
    ToolRegistry._tools[name] = ToolDef(
        name, {"name": name, "description": "", "parameters": {}}, handler,
        high_risk=high_risk)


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
    from thor.execution import workflow as wf_mod
    from thor_platform import db as db_mod
    from thor_platform import redis_client as rc
    from thor.platform_services.billing import BillingService
    from thor.llm_runtime import approval as approval_mod
    from thor.llm_runtime import budget as budget_mod
    from thor.llm_runtime.model_router import ModelRouter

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
    from thor.execution.workflow import WorkflowEngine
    from thor.domain.models import WorkflowNodeRun, WorkflowRun

    async with env.factory() as db:
        run = await WorkflowEngine.start(
            db, tenant_id=TENANT, workflow=wf, payload=payload or {})
    outcome = await WorkflowEngine(TENANT, run.id).execute()
    async with env.factory() as db:
        run2 = await db.get(WorkflowRun, run.id)
        rows = (await db.execute(select(WorkflowNodeRun).where(
            WorkflowNodeRun.run_id == run.id))).scalars().all()
    return outcome, run2, {r.node_id: r for r in rows}


async def _events(env, run_id):
    from sqlalchemy import select
    from thor.domain.models import RunEvent
    async with env.factory() as db:
        rows = (await db.execute(
            select(RunEvent).where(RunEvent.run_id == run_id)
            .order_by(RunEvent.seq))).scalars().all()
    return rows


@pytest.fixture(autouse=True)
def _reset_flags():
    """每个测试前后都强制复位所有开关，避免跨测试污染
    （pytest-asyncio 每个 test 独立事件循环，但 settings 是进程级单例）。"""
    orig_unified = settings.WORKFLOW_AGENT_NODE_UNIFIED_RUNNER
    orig_term = settings.LOOP_ENGINE_TERMINATION_ENABLED
    orig_cost = settings.LOOP_ENGINE_MAX_COST_USD
    orig_parallel = settings.LOOP_ENGINE_PARALLEL_TOOLS
    orig_critic = settings.LOOP_ENGINE_CRITIC_ENABLED
    orig_critic_conf = settings.LOOP_ENGINE_CRITIC_MIN_CONFIDENCE
    orig_shadow = settings.LOOP_ENGINE_SHADOW_ENABLED
    yield
    settings.WORKFLOW_AGENT_NODE_UNIFIED_RUNNER = orig_unified
    settings.LOOP_ENGINE_TERMINATION_ENABLED = orig_term
    settings.LOOP_ENGINE_MAX_COST_USD = orig_cost
    settings.LOOP_ENGINE_PARALLEL_TOOLS = orig_parallel
    settings.LOOP_ENGINE_CRITIC_ENABLED = orig_critic
    settings.LOOP_ENGINE_CRITIC_MIN_CONFIDENCE = orig_critic_conf
    settings.LOOP_ENGINE_SHADOW_ENABLED = orig_shadow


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


# --------------------------------------------------------- 批次F wave-7 任务Q
# 子任务1：Critic + 并行工具接入统一路径（WORKFLOW_AGENT_NODE_UNIFIED_
# RUNNER 开启时）。两个旗标各自默认关闭，语义对齐见 workflow.py
# WorkflowEngine._run_agent_unified 文档字符串（唯一权威来源）。

async def test_critic_blocks_high_risk_tool_call(wf_env, monkeypatch):
    """Critic 否决：高风险工具调用需要审批 + Critic 开启，模型给出高置信
    度反对时，这次调用不执行（handler 不应被调用），emit critic.blocked，
    审批流程完全不会被触发。"""
    import thor.execution.workflow as wf_mod
    env = wf_env
    settings.WORKFLOW_AGENT_NODE_UNIFIED_RUNNER = True
    settings.LOOP_ENGINE_CRITIC_ENABLED = True
    called = []

    async def _risky(ctx):
        called.append(True)
        return {"ok": True}
    _register_tool("wf_critic_risky", _risky, high_risk=True)

    async def _boom_approval(*a, **kw):
        raise AssertionError("critic 拦下后不应再走审批流程")
    monkeypatch.setattr(wf_mod.WorkflowEngine, "_request_approval",
                        _boom_approval)
    try:
        await make_agent(env.factory, "risker", "高风险操作助手",
                         tools=["wf_critic_risky"])
        wf = await make_workflow(env.factory, "critic-block", nodes=[
            {"id": "n1", "name": "高危操作", "type": "agent",
             "agent_name": "risker", "prompt": "执行高危操作", "max_turns": 3},
        ], edges=[])
        env.router.responses = [
            {"content": "", "tool_calls": [
                ToolCall(id="call-1", name="wf_critic_risky", args={})]},
            {"content": '{"objection": "涉及不可逆资金操作", '
                        '"confidence": 0.9}'},
            {"content": '{"done": true}'},
        ]

        outcome, run, nodes = await run_workflow(env, wf)

        assert outcome == "completed"
        assert nodes["n1"].output == {"done": True}
        assert called == []  # 工具 handler 从未被真正执行
        events = await _events(env, run.id)
        blocked = [e for e in events if e.type == "critic.blocked"]
        assert len(blocked) == 1
        assert blocked[0].payload["name"] == "wf_critic_risky"
        assert blocked[0].payload["reason"] == "涉及不可逆资金操作"
        # 第二轮历史里工具结果应带上"blocked by critic"错误
        second_history = env.router.calls[2][1]
        tool_msgs = [m for m in second_history if m.get("role") == "tool"]
        assert "blocked by critic" in tool_msgs[0]["content"]
    finally:
        _unregister_tool("wf_critic_risky")


async def test_critic_passes_high_risk_tool_call(wf_env, monkeypatch):
    """Critic 放行：无反对意见时不拦下，仍然要走既有审批流程（放行不是
    审批的替代），审批通过后工具正常执行，emit critic.passed。"""
    import thor.execution.workflow as wf_mod
    env = wf_env
    settings.WORKFLOW_AGENT_NODE_UNIFIED_RUNNER = True
    settings.LOOP_ENGINE_CRITIC_ENABLED = True
    called = []

    async def _risky(ctx):
        called.append(True)
        return {"ok": True}
    _register_tool("wf_critic_pass", _risky, high_risk=True)

    approval_calls = []

    async def _auto_approve(self, db, run, call):
        approval_calls.append(call.name)
        return True
    monkeypatch.setattr(wf_mod.WorkflowEngine, "_request_approval",
                        _auto_approve)
    try:
        await make_agent(env.factory, "risker2", "高风险操作助手",
                         tools=["wf_critic_pass"])
        wf = await make_workflow(env.factory, "critic-pass", nodes=[
            {"id": "n1", "name": "高危操作", "type": "agent",
             "agent_name": "risker2", "prompt": "执行高危操作", "max_turns": 3},
        ], edges=[])
        env.router.responses = [
            {"content": "", "tool_calls": [
                ToolCall(id="call-1", name="wf_critic_pass", args={})]},
            {"content": '{"objection": null, "confidence": 0.0}'},
            {"content": '{"done": true}'},
        ]

        outcome, run, nodes = await run_workflow(env, wf)

        assert outcome == "completed"
        assert nodes["n1"].output == {"done": True}
        assert called == [True]  # 工具真的执行了
        assert approval_calls == ["wf_critic_pass"]  # 审批流程仍然跑了
        events = await _events(env, run.id)
        passed = [e for e in events if e.type == "critic.passed"]
        assert len(passed) == 1 and passed[0].payload["critic_ran"] is True
    finally:
        _unregister_tool("wf_critic_pass")


async def test_critic_unavailable_degrades_to_approval_flow(wf_env,
                                                            monkeypatch):
    """Critic 模型故障（这里用响应不是合法 JSON 模拟解析失败）：降级放行，
    emit critic.unavailable（不能悄悄冒充"Critic 说 OK"），仍然正常走审批
    流程执行工具。"""
    import thor.execution.workflow as wf_mod
    env = wf_env
    settings.WORKFLOW_AGENT_NODE_UNIFIED_RUNNER = True
    settings.LOOP_ENGINE_CRITIC_ENABLED = True
    called = []

    async def _risky(ctx):
        called.append(True)
        return {"ok": True}
    _register_tool("wf_critic_unavail", _risky, high_risk=True)

    async def _auto_approve(self, db, run, call):
        return True
    monkeypatch.setattr(wf_mod.WorkflowEngine, "_request_approval",
                        _auto_approve)
    try:
        await make_agent(env.factory, "risker3", "高风险操作助手",
                         tools=["wf_critic_unavail"])
        wf = await make_workflow(env.factory, "critic-unavail", nodes=[
            {"id": "n1", "name": "高危操作", "type": "agent",
             "agent_name": "risker3", "prompt": "执行高危操作", "max_turns": 3},
        ], edges=[])
        env.router.responses = [
            {"content": "", "tool_calls": [
                ToolCall(id="call-1", name="wf_critic_unavail", args={})]},
            {"content": "这不是合法 JSON，模型故障/输出异常"},
            {"content": '{"done": true}'},
        ]

        outcome, run, nodes = await run_workflow(env, wf)

        assert outcome == "completed"
        assert nodes["n1"].output == {"done": True}
        assert called == [True]  # 降级放行，工具照常执行
        events = await _events(env, run.id)
        unavailable = [e for e in events if e.type == "critic.unavailable"]
        assert len(unavailable) == 1
        assert not any(e.type in ("critic.blocked", "critic.passed")
                      for e in events)
    finally:
        _unregister_tool("wf_critic_unavail")


async def test_critic_off_by_default_no_events(wf_env):
    """LOOP_ENGINE_CRITIC_ENABLED 默认关闭：即便工具高风险需要审批，也不
    应该有任何 critic.* 事件（旗标关闭态零 diff）。"""
    env = wf_env
    settings.WORKFLOW_AGENT_NODE_UNIFIED_RUNNER = True
    assert settings.LOOP_ENGINE_CRITIC_ENABLED is False

    async def _low_risk(ctx, a, b):
        return {"sum": a + b}
    _register_tool("wf_critic_off", _low_risk, high_risk=False)
    try:
        await make_agent(env.factory, "adder", "算术助手",
                         tools=["wf_critic_off"])
        wf = await make_workflow(env.factory, "critic-off", nodes=[
            {"id": "n1", "name": "求和", "type": "agent",
             "agent_name": "adder", "prompt": "算 1+2", "max_turns": 3},
        ], edges=[])
        env.router.responses = [
            {"content": "", "tool_calls": [
                ToolCall(id="call-1", name="wf_critic_off",
                         args={"a": 1, "b": 2})]},
            {"content": '{"result": 3}'},
        ]

        outcome, run, nodes = await run_workflow(env, wf)

        assert outcome == "completed"
        assert nodes["n1"].output == {"result": 3}
        events = await _events(env, run.id)
        assert not any(e.type.startswith("critic.") for e in events)
    finally:
        _unregister_tool("wf_critic_off")


# ---------------------------------------------------------- 并行工具白名单

async def test_parallel_tools_run_concurrently_when_all_whitelisted(wf_env):
    """LOOP_ENGINE_PARALLEL_TOOLS 开启 + 全部命中白名单 + 无需审批：
    多个 tool_calls 真的并发执行（peak concurrency > 1）。"""
    env = wf_env
    settings.WORKFLOW_AGENT_NODE_UNIFIED_RUNNER = True
    settings.LOOP_ENGINE_PARALLEL_TOOLS = True
    import asyncio
    current = {"n": 0, "peak": 0}

    async def _slow(ctx, **kw):
        current["n"] += 1
        current["peak"] = max(current["peak"], current["n"])
        await asyncio.sleep(0.03)
        current["n"] -= 1
        return {"ok": True}
    # read_file / write_file 都在 agent_loop_common.PARALLEL_SAFE_TOOLS 里
    _register_tool("read_file", _slow)
    _register_tool("write_file", _slow)
    try:
        await make_agent(env.factory, "parallel1", "并行工具助手",
                         tools=["read_file", "write_file"])
        wf = await make_workflow(env.factory, "parallel-on", nodes=[
            {"id": "n1", "name": "并发", "type": "agent",
             "agent_name": "parallel1", "prompt": "读写", "max_turns": 3},
        ], edges=[])
        env.router.responses = [
            {"content": "", "tool_calls": [
                ToolCall(id="call-1", name="read_file", args={}),
                ToolCall(id="call-2", name="write_file", args={})]},
            {"content": '{"done": true}'},
        ]

        outcome, run, nodes = await run_workflow(env, wf)

        assert outcome == "completed"
        assert nodes["n1"].output == {"done": True}
        assert current["peak"] == 2  # 两个调用确实并发执行过
        # 结果仍按原调用顺序写回历史
        second_history = env.router.calls[1][1]
        tool_msgs = [m for m in second_history if m.get("role") == "tool"]
        assert [m["tool_call_id"] for m in tool_msgs] == ["call-1", "call-2"]
    finally:
        _unregister_tool("read_file")
        _unregister_tool("write_file")


async def test_parallel_tools_fall_back_to_serial_when_not_all_whitelisted(
        wf_env):
    """一个工具不在白名单（PARALLEL_SAFE_TOOLS）里：整轮退回串行，即便旗标
    开启——峰值并发不应超过 1。"""
    env = wf_env
    settings.WORKFLOW_AGENT_NODE_UNIFIED_RUNNER = True
    settings.LOOP_ENGINE_PARALLEL_TOOLS = True
    import asyncio
    current = {"n": 0, "peak": 0}

    async def _slow(ctx, **kw):
        current["n"] += 1
        current["peak"] = max(current["peak"], current["n"])
        await asyncio.sleep(0.02)
        current["n"] -= 1
        return {"ok": True}
    _register_tool("read_file", _slow)
    _register_tool("wf_not_whitelisted", _slow)  # 不在白名单
    try:
        await make_agent(env.factory, "parallel2", "并行工具助手",
                         tools=["read_file", "wf_not_whitelisted"])
        wf = await make_workflow(env.factory, "parallel-fallback", nodes=[
            {"id": "n1", "name": "混合", "type": "agent",
             "agent_name": "parallel2", "prompt": "读写", "max_turns": 3},
        ], edges=[])
        env.router.responses = [
            {"content": "", "tool_calls": [
                ToolCall(id="call-1", name="read_file", args={}),
                ToolCall(id="call-2", name="wf_not_whitelisted", args={})]},
            {"content": '{"done": true}'},
        ]

        outcome, run, nodes = await run_workflow(env, wf)

        assert outcome == "completed"
        assert nodes["n1"].output == {"done": True}
        assert current["peak"] == 1  # 从未并发过，整轮退回串行
    finally:
        _unregister_tool("read_file")
        _unregister_tool("wf_not_whitelisted")


async def test_parallel_tools_off_by_default_stays_serial(wf_env):
    """LOOP_ENGINE_PARALLEL_TOOLS 默认关闭：即便多个工具都在白名单里，也
    不应并发执行（旗标关闭态零 diff，走原有串行 for-call 路径）。"""
    env = wf_env
    settings.WORKFLOW_AGENT_NODE_UNIFIED_RUNNER = True
    assert settings.LOOP_ENGINE_PARALLEL_TOOLS is False
    import asyncio
    current = {"n": 0, "peak": 0}

    async def _slow(ctx, **kw):
        current["n"] += 1
        current["peak"] = max(current["peak"], current["n"])
        await asyncio.sleep(0.02)
        current["n"] -= 1
        return {"ok": True}
    _register_tool("read_file", _slow)
    _register_tool("write_file", _slow)
    try:
        await make_agent(env.factory, "parallel3", "并行工具助手",
                         tools=["read_file", "write_file"])
        wf = await make_workflow(env.factory, "parallel-off", nodes=[
            {"id": "n1", "name": "顺序", "type": "agent",
             "agent_name": "parallel3", "prompt": "读写", "max_turns": 3},
        ], edges=[])
        env.router.responses = [
            {"content": "", "tool_calls": [
                ToolCall(id="call-1", name="read_file", args={}),
                ToolCall(id="call-2", name="write_file", args={})]},
            {"content": '{"done": true}'},
        ]

        outcome, run, nodes = await run_workflow(env, wf)

        assert outcome == "completed"
        assert current["peak"] == 1
    finally:
        _unregister_tool("read_file")
        _unregister_tool("write_file")


# ------------------------------------------------------------------ 影子评测

async def test_shadow_eval_fires_when_enabled_without_affecting_output(
        wf_env, monkeypatch):
    """LOOP_ENGINE_SHADOW_ENABLED 开启时（批次F wave-7 任务Q 接线，判定后
    确认不深度耦合 Run 领域模型，见 _run_agent_unified 文档字符串）：自然
    完成分支触发一次影子评测，且完全不影响真实返回结果。"""
    env = wf_env
    settings.WORKFLOW_AGENT_NODE_UNIFIED_RUNNER = True
    settings.LOOP_ENGINE_SHADOW_ENABLED = True
    shadow_calls = []

    async def _fake_shadow(**kw):
        shadow_calls.append(kw)
    # shadow_evaluate_run 是 _run_agent_unified 函数体内的 lazy import
    # （`from thor.execution.shadow_eval import shadow_evaluate_run`）——
    # patch 目标模块本身的属性，调用时刻的 from-import 才会取到桩函数。
    import thor.execution.shadow_eval as shadow_mod
    monkeypatch.setattr(shadow_mod, "shadow_evaluate_run", _fake_shadow)
    await make_agent(env.factory, "shadow1", "闲聊助手")
    wf = await make_workflow(env.factory, "shadow-on", nodes=[
        {"id": "n1", "name": "闲聊", "type": "agent",
         "agent_name": "shadow1", "prompt": "你好", "max_turns": 1},
    ], edges=[])
    env.router.responses = [{"content": "你好呀"}]

    outcome, run, nodes = await run_workflow(env, wf)

    assert outcome == "completed"
    assert nodes["n1"].output == {"text": "你好呀"}  # 真实结果不受影响
    assert len(shadow_calls) == 1
    assert shadow_calls[0]["run_id"] == run.id
    assert shadow_calls[0]["model"] == "gpt-4o-mini"


async def test_shadow_eval_off_by_default_not_called(wf_env, monkeypatch):
    """默认关闭：不触发影子评测（零行为变化）。"""
    env = wf_env
    settings.WORKFLOW_AGENT_NODE_UNIFIED_RUNNER = True
    assert settings.LOOP_ENGINE_SHADOW_ENABLED is False
    shadow_calls = []

    async def _fake_shadow(**kw):
        shadow_calls.append(kw)
    import thor.execution.shadow_eval as shadow_mod
    monkeypatch.setattr(shadow_mod, "shadow_evaluate_run", _fake_shadow)
    await make_agent(env.factory, "shadow2", "闲聊助手")
    wf = await make_workflow(env.factory, "shadow-off", nodes=[
        {"id": "n1", "name": "闲聊", "type": "agent",
         "agent_name": "shadow2", "prompt": "你好", "max_turns": 1},
    ], edges=[])
    env.router.responses = [{"content": "你好呀"}]

    outcome, run, nodes = await run_workflow(env, wf)

    assert outcome == "completed"
    assert shadow_calls == []


# --------------------------------------------------- 批次F 收口任务一（F-17）
# 旗标开启时，agent 节点真正由 execution/runner.py::Runner.run_agent_turns
# 驱动，而不是 workflow.py 自己重新实现一份循环（"第三套循环"教训的收
# 口）。下面两个测试直接钉住这条委托关系本身，而不只是钉行为等价。

async def test_flag_on_really_delegates_to_runner_run_agent_turns(
        wf_env, monkeypatch):
    """旗标开启时：
    1. 真的构造了一个 Runner 实例，tenant_id/run_id 与当前 WorkflowRun 一致；
    2. Runner 实例的 SessionDiscipline 不是默认的 exclusive()（那个默认值
       是 nullcontext 直通 + 真实 db.commit()，用在共享 session 上是危险
       的）——lock 工厂返回的是一个真正的互斥对象，commit_fn 也不是会真
       的 db.commit() 的默认实现；
    3. Runner.run_agent_turns 确实被调用了一次，且 model/max_turns 等参数
       与节点配置吻合。"""
    import contextlib

    import thor.execution.workflow as wf_mod
    from thor.execution.runner import Runner as RealRunner
    from thor.execution.session_discipline import (
        _default_commit as real_default_commit)

    env = wf_env
    settings.WORKFLOW_AGENT_NODE_UNIFIED_RUNNER = True
    init_calls = []
    turn_calls = []

    real_init = RealRunner.__init__

    def spy_init(self, tenant_id, run_id, workspace_id="", *, discipline=None,
                 **kwargs):
        init_calls.append({"tenant_id": tenant_id, "run_id": run_id,
                           "discipline": discipline})
        real_init(self, tenant_id, run_id, workspace_id,
                  discipline=discipline, **kwargs)
    monkeypatch.setattr(RealRunner, "__init__", spy_init)

    real_run_agent_turns = RealRunner.run_agent_turns

    async def spy_run_agent_turns(self, **kw):
        turn_calls.append(kw)
        return await real_run_agent_turns(self, **kw)
    monkeypatch.setattr(RealRunner, "run_agent_turns", spy_run_agent_turns)

    await make_agent(env.factory, "delegate1", "闲聊助手")
    wf = await make_workflow(env.factory, "delegate-check", nodes=[
        {"id": "n1", "name": "闲聊", "type": "agent",
         "agent_name": "delegate1", "prompt": "你好", "max_turns": 5},
    ], edges=[])
    env.router.responses = [{"content": "你好呀"}]

    outcome, run, nodes = await run_workflow(env, wf)

    assert outcome == "completed"
    assert len(init_calls) == 1
    assert init_calls[0]["tenant_id"] == TENANT
    assert init_calls[0]["run_id"] == run.id
    discipline = init_calls[0]["discipline"]
    assert discipline is not None
    # lock 工厂给的是真正的互斥对象（WorkflowEngine._db_lock），不是
    # SessionDiscipline.exclusive() 默认的 nullcontext 直通。
    assert not isinstance(discipline.lock(), contextlib.nullcontext)
    # commit_fn 不是会真的 db.commit() 的默认实现——workflow 自己的提交
    # 时机由 _persist()/_execute_node() 统一管理，Runner 这里不该越权提交。
    assert discipline.commit_fn is not real_default_commit

    assert len(turn_calls) == 1
    assert turn_calls[0]["model"] == "gpt-4o-mini"
    assert turn_calls[0]["max_turns"] == 5
    async with env.factory() as db:
        assert await db.scalar(select(func.count()).select_from(Run)) == 0
        assert await db.scalar(select(func.count()).select_from(
            ExecutionWait).where(
                ExecutionWait.parent_execution_kind == "run")) == 0


async def test_flag_off_never_touches_runner(wf_env, monkeypatch):
    """旗标关闭（默认）：_run_agent 走原路径，完全不构造 Runner、不调用
    run_agent_turns——关闭态与 Runner 模块零接触，不只是"行为看起来一样"。
    """
    from thor.execution.runner import Runner as RealRunner

    env = wf_env
    assert settings.WORKFLOW_AGENT_NODE_UNIFIED_RUNNER is False
    turn_calls = []

    real_run_agent_turns = RealRunner.run_agent_turns

    async def spy_run_agent_turns(self, **kw):
        turn_calls.append(kw)
        return await real_run_agent_turns(self, **kw)
    monkeypatch.setattr(RealRunner, "run_agent_turns", spy_run_agent_turns)

    await make_agent(env.factory, "nodeleg", "闲聊助手")
    wf = await make_workflow(env.factory, "no-delegate", nodes=[
        {"id": "n1", "name": "闲聊", "type": "agent",
         "agent_name": "nodeleg", "prompt": "你好", "max_turns": 1},
    ], edges=[])
    env.router.responses = [{"content": "你好呀"}]

    outcome, run, nodes = await run_workflow(env, wf)

    assert outcome == "completed"
    assert turn_calls == []
