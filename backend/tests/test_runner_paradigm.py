"""二期收口第一波任务二：LoopStrategy 配置选路（docs/phase2/plan.md §6，
"范式切换不改业务代码"这条指标）。

覆盖：
- ``Runner._resolve_paradigm``：未配置/配置成 "react"/配置成非法值 三种
  情况都解析为 ``LoopParadigm.REACT``（=现行为）。
- 默认（不配置 paradigm）：``_agent_loop`` 走原有硬编码循环，逐字节等
  价——这条由 tests/test_runner_loop_engine.py 等既有全部测试组合验证
  （它们构造的 Run 都不带 paradigm），这里只补一个直接断言。
- 配置成 plan_execute/debate 时：``_agent_loop`` 真的委托给对应的
  ``engine/loop/*Strategy`` 驱动（不是继续跑硬编码 ReAct 循环），工具执
  行仍复用 ``self._execute_tool``（安全语义不降级），并 emit
  "loop.paradigm_selected"。
- 断点续跑（start_turn > 0）时，即便配置了非默认 paradigm，也退回 ReAct
  硬编码循环从当前 turn 继续跑，不重新执行整个策略（见
  ``Runner._agent_loop_via_strategy`` 文档字符串"诚实的范围边界"）。

复用 tests/test_runner_loop_engine.py 里已经验证过的 ``_agent_loop`` 测试
脚手架（FakeUsage/FakeRouter/FakeAgents/_setup），只新增 paradigm 维度的
断言，不重新验证循环本体的既有分支（那些已经有专门测试覆盖）。
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from thor.domain.models import Run, RunStatus
from thor.engine.loop.strategy import LoopParadigm
from thor.execution import runner as runner_mod
from thor.execution.runner import Runner, RunOutcome
from thor.llm_runtime.model_provider import ModelResult, ToolCall


class FakeUsage:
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


def _make_run(agent_config=None):
    return Run(id="run-para-1", tenant_id="t1", session_id="s1",
              user_id="u1", status=RunStatus.running,
              agent_config=agent_config or {})


def _setup(monkeypatch, results):
    runner = Runner("t1", "run-para-1", "ws1")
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


# ---------------------------------------------------------------------------
# _resolve_paradigm 本身
# ---------------------------------------------------------------------------

def test_resolve_paradigm_defaults_to_react_when_unset():
    runner = Runner("t1", "run-para-1")
    assert runner._resolve_paradigm(_make_run()) is LoopParadigm.REACT
    assert runner._resolve_paradigm(_make_run(agent_config=None)) is \
        LoopParadigm.REACT


def test_resolve_paradigm_explicit_react_is_react():
    runner = Runner("t1", "run-para-1")
    run = _make_run(agent_config={"paradigm": "react"})
    assert runner._resolve_paradigm(run) is LoopParadigm.REACT


def test_resolve_paradigm_unknown_value_falls_back_to_react():
    runner = Runner("t1", "run-para-1")
    run = _make_run(agent_config={"paradigm": "not-a-real-paradigm"})
    assert runner._resolve_paradigm(run) is LoopParadigm.REACT


def test_resolve_paradigm_recognizes_all_four_members():
    runner = Runner("t1", "run-para-1")
    for value in ("react", "plan_execute", "reflexion", "debate"):
        run = _make_run(agent_config={"paradigm": value})
        assert runner._resolve_paradigm(run) is LoopParadigm(value)


# ---------------------------------------------------------------------------
# 默认（不配置 paradigm）：零行为变化的直接断言
# ---------------------------------------------------------------------------

async def test_default_no_paradigm_config_never_builds_strategy(
        db_session, monkeypatch):
    """未配置 paradigm：_agent_loop_via_strategy 完全不会被调用——选路点
    只增加了一次 dict.get + 枚举比较，不影响原有 REACT 硬编码路径。"""
    tools = SimpleNamespace(
        schemas=lambda only=None: [],
        requires_approval=lambda name, policy: False,
    )
    usage = FakeUsage()
    history = [{"role": "user", "content": "hi"}]
    results = [ModelResult(content="done", tool_calls=[],
                           usage={"prompt": 1, "completion": 1},
                           provider="p", cost_usd=0.01)]
    runner, emitted = _setup(monkeypatch, results)
    called = []
    runner._agent_loop_via_strategy = AsyncMock(
        side_effect=lambda *a, **k: called.append(True))

    run = _make_run()  # 无 paradigm 配置
    agents = FakeAgents()
    current = SimpleNamespace(name="default", model="gpt-4o", tool_names=[])
    outcome = await runner._agent_loop(db_session, run, agents, current,
                                       tools, {}, usage, history, start_turn=0)

    assert outcome == RunOutcome.COMPLETED
    assert called == []
    runner._finish.assert_awaited_once()


# ---------------------------------------------------------------------------
# 配置成非默认范式：真的委托给对应 Strategy 驱动
# ---------------------------------------------------------------------------

async def test_plan_execute_paradigm_drives_agent_loop_via_strategy(
        db_session, monkeypatch):
    """配置 paradigm=plan_execute：_agent_loop 委托给 PlanExecuteStrategy——
    先出完整计划（这里是一次工具调用），执行完再收尾一次给出最终结论。
    工具执行仍然经过 self._execute_tool（安全语义不因换范式而降级）。"""
    tools = SimpleNamespace(schemas=lambda only=None: [])
    usage = FakeUsage()
    history = [{"role": "user", "content": "帮我查一下库存"}]
    results = [
        ModelResult(content="", tool_calls=[
            ToolCall("c1", "check_stock", {"sku": "X1"})],
                   usage={"prompt": 1, "completion": 1}, provider="p",
                   cost_usd=0.02),
        ModelResult(content="库存充足", tool_calls=[],
                   usage={"prompt": 1, "completion": 1}, provider="p",
                   cost_usd=0.01),
    ]
    runner, emitted = _setup(monkeypatch, results)
    tool_calls = []

    async def fake_execute_tool(db, run, tools, policy, usage, call):
        tool_calls.append(call.name)
        return "in stock"
    runner._execute_tool = AsyncMock(side_effect=fake_execute_tool)

    run = _make_run(agent_config={"paradigm": "plan_execute"})
    agents = FakeAgents()
    current = SimpleNamespace(name="default", model="gpt-4o", tool_names=[])
    outcome = await runner._agent_loop(db_session, run, agents, current,
                                       tools, {}, usage, history, start_turn=0)

    assert outcome == RunOutcome.COMPLETED
    assert tool_calls == ["check_stock"]
    runner._finish.assert_awaited_once()
    finish_args = runner._finish.await_args.args
    assert finish_args[2] == "库存充足"  # (db, run, content, usage)
    selected = [p for t, p in emitted if t == "loop.paradigm_selected"]
    assert selected == [{"paradigm": "plan_execute"}]


async def test_debate_paradigm_drives_agent_loop_via_strategy(
        db_session, monkeypatch):
    """配置 paradigm=debate：多路候选 + 仲裁选出胜者，不执行任何工具
    （DebateStrategy 本身的设计——见 engine/loop/debate.py 顶部说明），
    最终结论是胜者候选的内容。"""
    tools = SimpleNamespace(schemas=lambda only=None: [])
    usage = FakeUsage()
    history = [{"role": "user", "content": "1+1等于几"}]
    results = [
        ModelResult(content="等于2", usage={"prompt": 1, "completion": 1},
                   provider="p", cost_usd=0.01),
        ModelResult(content="是2", usage={"prompt": 1, "completion": 1},
                   provider="p", cost_usd=0.01),
        ModelResult(content="2", usage={"prompt": 1, "completion": 1},
                   provider="p", cost_usd=0.01),
        ModelResult(content="0", usage={"prompt": 1, "completion": 1},
                   provider="p", cost_usd=0.005),  # 仲裁：选 index 0
    ]
    runner, emitted = _setup(monkeypatch, results)
    runner._execute_tool = AsyncMock(
        side_effect=AssertionError("debate 不应该执行任何工具"))

    run = _make_run(agent_config={"paradigm": "debate"})
    agents = FakeAgents()
    current = SimpleNamespace(name="default", model="gpt-4o", tool_names=[])
    outcome = await runner._agent_loop(db_session, run, agents, current,
                                       tools, {}, usage, history, start_turn=0)

    assert outcome == RunOutcome.COMPLETED
    runner._finish.assert_awaited_once()
    finish_args = runner._finish.await_args.args
    assert finish_args[2] == "等于2"  # index 0 候选胜出
    selected = [p for t, p in emitted if t == "loop.paradigm_selected"]
    assert selected == [{"paradigm": "debate"}]


# ---------------------------------------------------------------------------
# 断点续跑：非默认 paradigm 不影响 resume 语义
# ---------------------------------------------------------------------------

async def test_resumed_run_ignores_paradigm_and_uses_react_loop(
        db_session, monkeypatch):
    """start_turn > 0（断点续跑场景）：即便配置了非默认 paradigm，也不会
    重新执行整个策略——策略本身不是逐轮可恢复的单元（见
    _agent_loop_via_strategy 文档字符串），退回 REACT 硬编码循环从当前
    turn 继续跑。"""
    tools = SimpleNamespace(
        schemas=lambda only=None: [],
        requires_approval=lambda name, policy: False,
    )
    usage = FakeUsage()
    history = [{"role": "user", "content": "hi"},
              {"role": "assistant", "content": "继续之前的对话"}]
    results = [ModelResult(content="done", tool_calls=[],
                           usage={"prompt": 1, "completion": 1},
                           provider="p", cost_usd=0.01)]
    runner, emitted = _setup(monkeypatch, results)
    strategy_called = []
    runner._agent_loop_via_strategy = AsyncMock(
        side_effect=lambda *a, **k: strategy_called.append(True))

    run = _make_run(agent_config={"paradigm": "plan_execute"})
    agents = FakeAgents()
    current = SimpleNamespace(name="default", model="gpt-4o", tool_names=[])
    outcome = await runner._agent_loop(db_session, run, agents, current,
                                       tools, {}, usage, history, start_turn=2)

    assert outcome == RunOutcome.COMPLETED
    assert strategy_called == []  # 没有走策略分支
    runner._finish.assert_awaited_once()
