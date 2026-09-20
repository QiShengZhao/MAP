"""批次F wave-6 任务O：Runner session 独占假设可插拔化。

背景（见 agent/execution/session_discipline.py 模块顶部注释）：``Runner``
以前全程假设自己独占一个 ``AsyncSession``，循环体内直接裸 commit。本任务
给它加了两个可插拔点——``SessionDiscipline.lock()``（默认 nullcontext）和
``SessionDiscipline.commit(db)``（默认 ``await db.commit()``），本身不改变
任何默认路径的行为。

这里只测两件事：

1. **默认行为逐字节等价**：不传 discipline 时，``_agent_loop`` 每轮仍然
   真实调用一次 ``db.commit()``（对齐改造前「checkpoint(commit=False) 紧跟
   db.commit()」每轮一次的既有行为），commit 次数与轮数一一对应。
2. **共享 session 模式的正确性**：注入一个「记录型」discipline，
   ``commit_fn`` 只记录调用、不真的碰 db.commit；断言循环跑完之后真实
   ``db.commit`` 从未被调用过，而记录型 discipline 的 ``commit``／``lock``
   都按预期的顺序被触发——这就是给下一波「workflow agent 节点复用
   Runner、传入共享 session」铺路的正确性证据。

复用 ``test_runner_loop_engine.py`` 里已经验证过的 ``_agent_loop`` 测试脚
手架（FakeUsage/FakeRouter/FakeAgents/_setup），只是新增关于 discipline 的
断言，不重新验证 termination/parallel-tools 那些已经覆盖过的分支。
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from thor.domain.models import Run, RunStatus
from thor.execution import runner as runner_mod
from thor.execution.runner import Runner, RunOutcome
from thor.execution.session_discipline import SessionDiscipline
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


def _make_run():
    return Run(id="run-disc-1", tenant_id="t1", session_id="s1",
              user_id="u1", status=RunStatus.running)


def _setup(monkeypatch, results, *, discipline=None):
    """与 test_runner_loop_engine.py 的 _setup 同构：接好 _agent_loop 依赖的
    协作对象/外部服务。多了一个可选 discipline 参数，用来注入本测试专用的
    记录型 discipline；不传时 Runner 用自己的默认值（exclusive()）。
    """
    runner = Runner("t1", "run-disc-1", "ws1", discipline=discipline)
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


async def _run_loop(runner, db_session, tools, policy, usage, history, start_turn=0):
    run = _make_run()
    agents = FakeAgents()
    current = SimpleNamespace(name="default", model="gpt-4o", tool_names=[])
    return await runner._agent_loop(db_session, run, agents, current, tools,
                                    policy, usage, history, start_turn=start_turn)


def _two_turn_results():
    """第一轮吐一个不需要审批的工具调用，第二轮收尾——刚好触发
    _agent_loop 里两次「checkpoint(commit=False) 紧跟一次 commit」的循环头，
    第二轮进入 _finish（已 stub）后提前 return，不会再触发第三次。
    """
    return [
        ModelResult(content="", tool_calls=[ToolCall("c1", "echo", {})],
                   usage={"prompt": 1, "completion": 1}, provider="p", cost_usd=0.01),
        ModelResult(content="done", tool_calls=[], usage={"prompt": 1, "completion": 1},
                   provider="p", cost_usd=0.01),
    ]


class RecordingDiscipline(SessionDiscipline):
    """记录型 discipline：记录 lock 进入/退出与 commit 调用的顺序，commit_fn
    默认不碰真实 db.commit（模拟「共享 session、延迟到外层统一提交」）。

    用 dataclass 子类是为了拿到 SessionDiscipline 本身的 lock()/commit()
    包装方法（它们只是薄薄转发到 lock_factory/commit_fn），只重写构造出的
    lock_factory/commit_fn 行为不够灵活（想要一个跨多次调用共享同一个 events
    列表的闭包），所以直接在子类里覆写两个方法本体，字段沿用父类默认值。
    """

    def __init__(self, events: list, real_commit: bool = False):
        object.__setattr__(self, "events", events)
        object.__setattr__(self, "real_commit", real_commit)
        super().__init__()

    def lock(self):
        events = self.events

        class _Ctx:
            async def __aenter__(inner_self):
                events.append("lock_enter")
                return None

            async def __aexit__(inner_self, exc_type, exc, tb):
                events.append("lock_exit")
                return False

        return _Ctx()

    async def commit(self, db) -> None:
        self.events.append("commit")
        if self.real_commit:
            await db.commit()


# ---------------------------------------------------------------------------
# 1. 默认行为逐字节等价：不传 discipline 时，每轮真实 commit 一次
# ---------------------------------------------------------------------------

async def test_default_discipline_commits_once_per_turn(db_session, monkeypatch):
    """改造前：_agent_loop 每轮循环头是
    ``StateService.checkpoint(..., commit=False)`` 紧跟裸 ``await db.commit()``
    ——每进入一轮循环体就真实 commit 一次。改造后默认 discipline 必须保持
    这个次数完全不变：两轮循环（第二轮进 _finish 提前返回）应该恰好
    commit 两次。
    """
    tools = SimpleNamespace(
        schemas=lambda only=None: [],
        requires_approval=lambda name, policy: False,
    )
    usage = FakeUsage()
    history = [{"role": "user", "content": "hi"}]
    runner, emitted = _setup(monkeypatch, _two_turn_results())
    assert runner._discipline == SessionDiscipline.exclusive()
    runner._execute_tool = AsyncMock(return_value="ok")

    commit_calls = []
    real_commit = db_session.commit

    async def counting_commit():
        commit_calls.append(1)
        await real_commit()

    monkeypatch.setattr(db_session, "commit", counting_commit)

    outcome = await _run_loop(runner, db_session, tools, {}, usage, history)

    assert outcome == RunOutcome.COMPLETED
    assert len(commit_calls) == 2  # 两轮循环头各真实 commit 一次
    runner._finish.assert_awaited_once()


# ---------------------------------------------------------------------------
# 2. 共享 session 模式：注入 deferred-commit discipline 后循环内不真的 commit
# ---------------------------------------------------------------------------

async def test_injected_discipline_defers_commit_and_wraps_with_lock(db_session, monkeypatch):
    tools = SimpleNamespace(
        schemas=lambda only=None: [],
        requires_approval=lambda name, policy: False,
    )
    usage = FakeUsage()
    history = [{"role": "user", "content": "hi"}]

    events: list[str] = []
    discipline = RecordingDiscipline(events, real_commit=False)
    runner, emitted = _setup(monkeypatch, _two_turn_results(), discipline=discipline)
    runner._execute_tool = AsyncMock(return_value="ok")

    commit_calls = []
    real_commit = db_session.commit

    async def counting_commit():
        commit_calls.append(1)
        await real_commit()

    monkeypatch.setattr(db_session, "commit", counting_commit)

    outcome = await _run_loop(runner, db_session, tools, {}, usage, history)

    assert outcome == RunOutcome.COMPLETED
    # 真实 db.commit 一次都没被触发——deferred-commit 策略生效。
    assert commit_calls == []
    # 但记录型 discipline 自己的 commit() 按轮数被调用了（两轮循环头各一次）。
    assert events.count("commit") == 2
    # lock 进入/退出严格配对，且每次 commit 之前都先进了 lock（对应实现里
    # `async with self._discipline.lock(): ... await self._discipline.commit(db)`
    # 这个包裹结构）。
    assert events.count("lock_enter") == events.count("lock_exit")
    assert events.count("lock_enter") >= events.count("commit")
    for i, ev in enumerate(events):
        if ev == "commit":
            assert events[i - 1] == "lock_enter" or "lock_enter" in events[:i]


async def test_injected_discipline_lock_wraps_checkpoint_segment_exactly(db_session, monkeypatch):
    """更精确地锁定「lock 包裹的就是 checkpoint+commit 这一段」：单轮循环
    （不触发工具调用分支，第一次模型响应就没有 tool_calls，直接进
    ``_finish`` 提前 return）应该只产生一次 lock_enter/commit/lock_exit
    三元组。
    """
    tools = SimpleNamespace(
        schemas=lambda only=None: [],
        requires_approval=lambda name, policy: False,
    )
    usage = FakeUsage()
    history = [{"role": "user", "content": "hi"}]
    results = [
        ModelResult(content="done", tool_calls=[], usage={"prompt": 1, "completion": 1},
                   provider="p", cost_usd=0.01),
    ]
    events: list[str] = []
    discipline = RecordingDiscipline(events, real_commit=False)
    runner, emitted = _setup(monkeypatch, results, discipline=discipline)

    outcome = await _run_loop(runner, db_session, tools, {}, usage, history)

    assert outcome == RunOutcome.COMPLETED
    assert events == ["lock_enter", "commit", "lock_exit"]
