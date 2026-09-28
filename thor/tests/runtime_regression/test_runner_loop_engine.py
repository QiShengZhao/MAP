"""批次F 阶段一：Loop Engine 接线（docs/phase2/plan.md §2.1）。

只测 ``_agent_loop`` 里新增的两处 feature-flag 接线：

1. ``LOOP_ENGINE_TERMINATION_ENABLED``（默认 False）：开启时每轮工具调用
   处理完毕调用 ``agent.engine.loop.termination.evaluate``，命中即提前结束
   本轮并发 ``loop.terminated`` 事件。
2. ``LOOP_ENGINE_PARALLEL_TOOLS``（默认 False）：开启且这一轮全部
   tool_calls 都不需要审批/不是 handoff/子agent 时，用 ``asyncio.gather``
   并发执行，写回历史的顺序仍按模型给出的调用顺序。

两个开关都关时，执行路径要与现状逐字节等价——用 monkeypatch 断言
``termination.evaluate`` 和 ``asyncio.gather`` 都没被调用来验证。

为了只测 ``_agent_loop`` 自身的分支逻辑（而不是重新验证审批子系统、
Guardrails、真实模型路由等已经有专门测试覆盖的东西），这里把
``Runner._execute_tool``／``Runner._finish``／``Runner.emit`` 等协作方法
换成轻量 stub，只留 ``_agent_loop`` 本体在跑真代码。
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from thor.domain.models import Run, RunStatus
from thor.execution import runner as runner_mod
from thor.execution.runner import Runner, RunOutcome
from thor.engine.loop import termination as loop_termination
from thor.llm_runtime.model_provider import ModelResult, ToolCall


class FakeUsage:
    """UsageMeter 的最小替身：只留 _agent_loop 真正会用到的那几个接口。"""

    def __init__(self):
        self.cost_usd = 0.0
        self.tool_calls: dict[str, int] = {}

    def add_tokens(self, usage, model="", provider="", cost_usd=0.0):
        self.cost_usd += cost_usd

    async def check_token_quota(self, policy):
        return None

    def add_tool_call(self, name):
        self.tool_calls[name] = self.tool_calls.get(name, 0) + 1

    def snapshot(self):
        return {"cost_usd": self.cost_usd, "tool_calls": self.tool_calls}


class FakeRouter:
    """ModelRouter 的替身：按顺序吐出预置的 ModelResult。"""

    def __init__(self, results):
        self._results = list(results)

    @staticmethod
    def estimate_tokens(history):
        return 64, 128

    def estimate_cost_usd(self, provider, model, est_p, est_c):
        return 0.0001

    async def chat(self, model, messages, tools, on_delta=None, on_provider=None,
                   tenant_id=None, tenant_token=None):
        return self._results.pop(0)


class FakeAgents:
    def parse_handoff(self, name):
        return None

    def parse_agent_tool(self, name):
        return None

    def virtual_tool_schemas(self, current):
        return []


def _make_run():
    return Run(id="run-loop-1", tenant_id="t1", session_id="s1",
              user_id="u1", status=RunStatus.running)


def _setup(monkeypatch, results):
    """接好 _agent_loop 依赖的所有协作对象/外部服务，返回可直接调用的 runner。"""
    runner = Runner("t1", "run-loop-1", "ws1")
    runner.pause_ctl = SimpleNamespace(pause_requested=AsyncMock(return_value=None))

    emitted = []

    async def capture_emit(db, type_, payload):
        emitted.append((type_, payload))

    runner.emit = capture_emit
    runner._finish = AsyncMock(return_value=None)
    runner._fail = AsyncMock(return_value=None)

    monkeypatch.setattr(runner_mod, "ModelRouter",
                        SimpleNamespace(get=lambda: FakeRouter(results)))
    monkeypatch.setattr(runner_mod.BillingService, "get_tenant_newapi_token",
                        AsyncMock(return_value=""))
    monkeypatch.setattr(runner_mod.BillingService, "check_monthly_quota",
                        AsyncMock(return_value=True))
    monkeypatch.setattr(runner_mod.BudgetGuard, "reserve", AsyncMock(return_value=None))
    monkeypatch.setattr(runner_mod.BudgetGuard, "settle", AsyncMock(return_value=None))
    monkeypatch.setattr(runner_mod.CostTimeseries, "record", AsyncMock(return_value=None))
    monkeypatch.setattr(runner_mod.StateService, "checkpoint", AsyncMock(return_value=None))
    monkeypatch.setattr(runner_mod.redis_client, "get", AsyncMock(return_value=None))

    return runner, emitted


async def _run_loop(runner, db_session, tools, policy, usage, history):
    run = _make_run()
    agents = FakeAgents()
    current = SimpleNamespace(name="default", model="gpt-4o", tool_names=[])
    return await runner._agent_loop(db_session, run, agents, current, tools,
                                    policy, usage, history, start_turn=0)


# ---------------------------------------------------------------------------
# 开关全关：现状零变化
# ---------------------------------------------------------------------------

async def test_flags_off_termination_and_parallel_never_invoked(db_session, monkeypatch):
    assert runner_mod.settings.LOOP_ENGINE_TERMINATION_ENABLED is False
    assert runner_mod.settings.LOOP_ENGINE_PARALLEL_TOOLS is False

    monkeypatch.setattr(loop_termination, "evaluate",
                        lambda *a, **k: (_ for _ in ()).throw(
                            AssertionError("termination.evaluate must not run")))
    gather_spy = AsyncMock(side_effect=AssertionError("asyncio.gather must not run"))
    monkeypatch.setattr(runner_mod.asyncio, "gather", gather_spy)

    tools = SimpleNamespace(
        schemas=lambda only=None: [],
        requires_approval=lambda name, policy: False,
    )
    usage = FakeUsage()
    history = [{"role": "user", "content": "hi"}]

    # 两个 tool_calls、都不需要审批——若并行开关的门禁写反了，这里就会踩到
    # gather_spy；下一轮模型不再要工具，收尾走 _finish。
    results = [
        ModelResult(content="", tool_calls=[
            ToolCall("c1", "echo", {"x": 1}),
            ToolCall("c2", "echo", {"x": 2}),
        ], usage={"prompt": 1, "completion": 1}, provider="p", cost_usd=0.01),
        ModelResult(content="done", tool_calls=[], usage={"prompt": 1, "completion": 1},
                   provider="p", cost_usd=0.01),
    ]
    runner, emitted = _setup(monkeypatch, results)
    runner._execute_tool = AsyncMock(side_effect=lambda db, run, tools, policy, usage, call:
                                     f"out-{call.name}")

    outcome = await _run_loop(runner, db_session, tools, {}, usage, history)

    assert outcome == RunOutcome.COMPLETED
    runner._finish.assert_awaited_once()
    assert not any(t == "loop.terminated" for t, _ in emitted)


# ---------------------------------------------------------------------------
# LOOP_ENGINE_TERMINATION_ENABLED
# ---------------------------------------------------------------------------

async def test_termination_cost_exceeded_stops_and_emits_event(db_session, monkeypatch):
    monkeypatch.setattr(runner_mod.settings, "LOOP_ENGINE_TERMINATION_ENABLED", True)

    tools = SimpleNamespace(
        schemas=lambda only=None: [],
        requires_approval=lambda name, policy: False,
    )
    usage = FakeUsage()
    history = [{"role": "user", "content": "hi"}]

    # 成本硬顶必须显式配置——不吃 TerminationPolicy 的默认值 2.0（那是走私
    # 的产品决策）。这里显式设 LOOP_ENGINE_MAX_COST_USD=2.0，cost_usd=3.0
    # 单轮即超过。
    monkeypatch.setattr(runner_mod.settings, "LOOP_ENGINE_MAX_COST_USD", 2.0)
    results = [
        ModelResult(content="", tool_calls=[ToolCall("c1", "echo", {})],
                   usage={"prompt": 1, "completion": 1}, provider="p", cost_usd=3.0),
    ]
    runner, emitted = _setup(monkeypatch, results)
    runner._execute_tool = AsyncMock(return_value="ok")

    outcome = await _run_loop(runner, db_session, tools, {}, usage, history)

    assert outcome == RunOutcome.COMPLETED
    runner._finish.assert_awaited_once()
    terminated = [p for t, p in emitted if t == "loop.terminated"]
    assert terminated and terminated[0]["reason"] == "cost_exceeded"
    assert terminated[0]["turn"] == 0


async def test_termination_cost_never_triggers_when_max_cost_unset(db_session, monkeypatch):
    """LOOP_ENGINE_MAX_COST_USD 默认 0——必须映射成 float("inf")，而不是
    偷偷吃 TerminationPolicy.max_cost_usd 的默认值 2.0。哪怕单轮花了
    $999，只要没人显式配置 LOOP_ENGINE_MAX_COST_USD，就不该被判
    cost_exceeded（也验证 confidence_threshold 被显式传成 inf，不会被
    confidence=0.0 意外命中，也不会被这笔巨额花费顺带误判成别的判据）。
    """
    monkeypatch.setattr(runner_mod.settings, "LOOP_ENGINE_TERMINATION_ENABLED", True)
    assert runner_mod.settings.LOOP_ENGINE_MAX_COST_USD == 0.0

    tools = SimpleNamespace(
        schemas=lambda only=None: [],
        requires_approval=lambda name, policy: False,
    )
    usage = FakeUsage()
    history = [{"role": "user", "content": "hi"}]
    results = [
        ModelResult(content="", tool_calls=[ToolCall("c1", "echo", {})],
                   usage={"prompt": 1, "completion": 1}, provider="p", cost_usd=999.0),
        ModelResult(content="done", tool_calls=[], usage={"prompt": 1, "completion": 1},
                   provider="p", cost_usd=0.01),
    ]
    runner, emitted = _setup(monkeypatch, results)
    runner._execute_tool = AsyncMock(return_value="ok")

    outcome = await _run_loop(runner, db_session, tools, {}, usage, history)

    assert outcome == RunOutcome.COMPLETED
    assert not any(t == "loop.terminated" for t, _ in emitted)
    runner._finish.assert_awaited_once()  # 走的是正常「无 tool_calls」收尾，不是提前终止


async def test_termination_marginal_gain_decay_stops(db_session, monkeypatch):
    monkeypatch.setattr(runner_mod.settings, "LOOP_ENGINE_TERMINATION_ENABLED", True)

    # 没有真实的边际收益信号来源（阶段一只喂 cost_usd_spent），所以这里
    # 直接把 evaluate 换成强制判定，专测 _agent_loop 收到 should_stop=True
    # 之后的处理路径（emit + _finish + 提前返回），而不是纯函数本身的判据
    # ——那部分 termination.py 自己的单测已经覆盖。
    forced = loop_termination.TerminationDecision(True, "marginal_gain_decay")
    monkeypatch.setattr(loop_termination, "evaluate", lambda *a, **k: forced)

    tools = SimpleNamespace(
        schemas=lambda only=None: [],
        requires_approval=lambda name, policy: False,
    )
    usage = FakeUsage()
    history = [{"role": "user", "content": "hi"}]
    results = [
        ModelResult(content="", tool_calls=[ToolCall("c1", "echo", {})],
                   usage={"prompt": 1, "completion": 1}, provider="p", cost_usd=0.01),
    ]
    runner, emitted = _setup(monkeypatch, results)
    runner._execute_tool = AsyncMock(return_value="ok")

    outcome = await _run_loop(runner, db_session, tools, {}, usage, history)

    assert outcome == RunOutcome.COMPLETED
    runner._finish.assert_awaited_once()
    terminated = [p for t, p in emitted if t == "loop.terminated"]
    assert terminated and terminated[0]["reason"] == "marginal_gain_decay"


# ---------------------------------------------------------------------------
# LOOP_ENGINE_PARALLEL_TOOLS
# ---------------------------------------------------------------------------

async def test_parallel_tools_run_concurrently_with_ordered_results(db_session, monkeypatch):
    """两个白名单工具（run_command/read_file，均已核实只碰沙箱不碰
    ctx.db）并发执行；同时验证 emit 调用序——tool.call ×2 必须都在
    tool.result ×2 之前（对应实现里「先串行 emit tool.call + 检查，再并发
    执行，再串行补 tool.result」的三段式），且顺序与模型给出的调用顺序
    一致（c1 先于 c2）。这就是问题1修复后 AsyncSession 只在串行段被用到
    的可观测证据。
    """
    monkeypatch.setattr(runner_mod.settings, "LOOP_ENGINE_PARALLEL_TOOLS", True)
    monkeypatch.setattr(runner_mod.Guardrails, "check_tool_call", AsyncMock(return_value=None))
    monkeypatch.setattr(runner_mod.PolicyService, "check_tool_allowed",
                        lambda policy, name: None)

    tools = SimpleNamespace(
        schemas=lambda only=None: [],
        requires_approval=lambda name, policy: False,
        execute=AsyncMock(side_effect=lambda ctx, call: _fake_tool_output(call)),
    )
    usage = FakeUsage()
    history = [{"role": "user", "content": "hi"}]
    results = [
        ModelResult(content="", tool_calls=[
            ToolCall("c1", "run_command", {}), ToolCall("c2", "read_file", {})],
                   usage={"prompt": 1, "completion": 1}, provider="p", cost_usd=0.01),
        ModelResult(content="done", tool_calls=[], usage={"prompt": 1, "completion": 1},
                   provider="p", cost_usd=0.01),
    ]
    runner, emitted = _setup(monkeypatch, results)

    real_gather = runner_mod.asyncio.gather
    gather_calls = []

    async def spying_gather(*aws, **kw):
        gather_calls.append(len(aws))
        return await real_gather(*aws, **kw)

    monkeypatch.setattr(runner_mod.asyncio, "gather", spying_gather)

    outcome = await _run_loop(runner, db_session, tools, {}, usage, history)

    assert outcome == RunOutcome.COMPLETED
    assert gather_calls == [2]  # 两个 tool_calls 一并进了 gather
    tool_msgs = [m for m in history if m.get("role") == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["c1", "c2"]
    assert [m["content"] for m in tool_msgs] == ["out-run_command", "out-read_file"]

    types_seq = [t for t, _ in emitted]
    call_positions = [i for i, t in enumerate(types_seq) if t == "tool.call"]
    result_positions = [i for i, t in enumerate(types_seq) if t == "tool.result"]
    assert len(call_positions) == 2 and len(result_positions) == 2
    assert max(call_positions) < min(result_positions)  # 全部 call 在全部 result 之前
    call_ids_in_order = [emitted[i][1]["id"] for i in call_positions]
    result_ids_in_order = [emitted[i][1]["id"] for i in result_positions]
    assert call_ids_in_order == ["c1", "c2"]
    assert result_ids_in_order == ["c1", "c2"]


def _fake_tool_output(call):
    return f"out-{call.name}"


async def test_parallel_tools_falls_back_to_serial_when_approval_required(db_session, monkeypatch):
    monkeypatch.setattr(runner_mod.settings, "LOOP_ENGINE_PARALLEL_TOOLS", True)

    # c1 是白名单工具，但 c2 需要审批：整轮必须退回串行路径，绝不能让
    # c1/c2 混入并发绕过审批。
    tools = SimpleNamespace(
        schemas=lambda only=None: [],
        requires_approval=lambda name, policy: name == "needs_approval",
    )
    usage = FakeUsage()
    history = [{"role": "user", "content": "hi"}]
    results = [
        ModelResult(content="", tool_calls=[
            ToolCall("c1", "run_command", {}), ToolCall("c2", "needs_approval", {})],
                   usage={"prompt": 1, "completion": 1}, provider="p", cost_usd=0.01),
        ModelResult(content="done", tool_calls=[], usage={"prompt": 1, "completion": 1},
                   provider="p", cost_usd=0.01),
    ]
    runner, emitted = _setup(monkeypatch, results)

    async def fake_execute(db, run, tools, policy, usage, call):
        return f"out-{call.name}"

    runner._execute_tool = AsyncMock(side_effect=fake_execute)

    gather_spy = AsyncMock(side_effect=AssertionError("must stay serial when approval needed"))
    monkeypatch.setattr(runner_mod.asyncio, "gather", gather_spy)

    outcome = await _run_loop(runner, db_session, tools, {}, usage, history)

    assert outcome == RunOutcome.COMPLETED
    gather_spy.assert_not_called()
    tool_msgs = [m for m in history if m.get("role") == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["c1", "c2"]
    assert [m["content"] for m in tool_msgs] == ["out-run_command", "out-needs_approval"]


async def test_parallel_tools_falls_back_to_serial_when_tool_not_whitelisted(db_session, monkeypatch):
    """两个 tool_calls 都不需要审批，但其中一个（memory_write）不在
    ``_PARALLEL_SAFE_TOOLS`` 白名单——它的 handler 直接用 ctx.db 写库，混进
    并发就是问题1那种 AsyncSession 并发使用。整轮必须退回串行。"""
    monkeypatch.setattr(runner_mod.settings, "LOOP_ENGINE_PARALLEL_TOOLS", True)

    tools = SimpleNamespace(
        schemas=lambda only=None: [],
        requires_approval=lambda name, policy: False,
    )
    usage = FakeUsage()
    history = [{"role": "user", "content": "hi"}]
    results = [
        ModelResult(content="", tool_calls=[
            ToolCall("c1", "run_command", {}), ToolCall("c2", "memory_write", {})],
                   usage={"prompt": 1, "completion": 1}, provider="p", cost_usd=0.01),
        ModelResult(content="done", tool_calls=[], usage={"prompt": 1, "completion": 1},
                   provider="p", cost_usd=0.01),
    ]
    runner, emitted = _setup(monkeypatch, results)

    async def fake_execute(db, run, tools, policy, usage, call):
        return f"out-{call.name}"

    runner._execute_tool = AsyncMock(side_effect=fake_execute)

    gather_spy = AsyncMock(side_effect=AssertionError("must stay serial when tool not whitelisted"))
    monkeypatch.setattr(runner_mod.asyncio, "gather", gather_spy)

    outcome = await _run_loop(runner, db_session, tools, {}, usage, history)

    assert outcome == RunOutcome.COMPLETED
    gather_spy.assert_not_called()
    tool_msgs = [m for m in history if m.get("role") == "tool"]
    assert [m["tool_call_id"] for m in tool_msgs] == ["c1", "c2"]
    assert [m["content"] for m in tool_msgs] == ["out-run_command", "out-memory_write"]


async def test_parallel_flag_off_uses_serial_path_even_with_multiple_calls(db_session, monkeypatch):
    assert runner_mod.settings.LOOP_ENGINE_PARALLEL_TOOLS is False

    tools = SimpleNamespace(
        schemas=lambda only=None: [],
        requires_approval=lambda name, policy: False,
    )
    usage = FakeUsage()
    history = [{"role": "user", "content": "hi"}]
    results = [
        ModelResult(content="", tool_calls=[
            ToolCall("c1", "alpha", {}), ToolCall("c2", "beta", {})],
                   usage={"prompt": 1, "completion": 1}, provider="p", cost_usd=0.01),
        ModelResult(content="done", tool_calls=[], usage={"prompt": 1, "completion": 1},
                   provider="p", cost_usd=0.01),
    ]
    runner, emitted = _setup(monkeypatch, results)

    async def fake_execute(db, run, tools, policy, usage, call):
        return f"out-{call.name}"

    runner._execute_tool = AsyncMock(side_effect=fake_execute)

    gather_spy = AsyncMock(side_effect=AssertionError("flag off must not touch gather"))
    monkeypatch.setattr(runner_mod.asyncio, "gather", gather_spy)

    outcome = await _run_loop(runner, db_session, tools, {}, usage, history)

    assert outcome == RunOutcome.COMPLETED
    gather_spy.assert_not_called()
