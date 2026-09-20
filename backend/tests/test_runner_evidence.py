"""批次F wave-7 任务R 子任务1：证据链接进 runner
（``Runner._agent_loop``/``_execute_tool``/``_execute_tools_parallel``/
``_run_critic`` 里新增的 ``LOOP_ENGINE_EVIDENCE_ENABLED`` 接线）。

只测接线本身，不重新验证 ``EvidenceRecord``/``ToolCallEvidence``/
``CriticObjection`` 的构造期不变量（那部分 ``test_engine_evidence.py`` 已经
覆盖）——这里验证的是"runner 真的在每个决策轮恰好落一条
``evidence.recorded`` 事件，且字段是本轮的真实数据，不是编造的"。

复用 ``test_runner_loop_engine.py`` 里已经验证过的 ``_agent_loop`` 测试脚
手架（FakeUsage/FakeRouter/FakeAgents/_setup），只是新增关于 evidence 的
断言。
"""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from thor.domain.models import Run, RunStatus
from thor.engine.harness.evidence import EvidenceRecord
from thor.engine.loop import critic as loop_critic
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


def _make_run():
    return Run(id="run-ev-1", tenant_id="t1", session_id="s1",
              user_id="u1", status=RunStatus.running)


def _setup(monkeypatch, results):
    runner = Runner("t1", "run-ev-1", "ws1")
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


def _evidence_events(emitted):
    return [p for t, p in emitted if t == "evidence.recorded"]


# ---------------------------------------------------------------------------
# 开关关：零 evidence 事件
# ---------------------------------------------------------------------------

async def test_flag_off_emits_no_evidence_events(db_session, monkeypatch):
    assert runner_mod.settings.LOOP_ENGINE_EVIDENCE_ENABLED is False

    tools = SimpleNamespace(
        schemas=lambda only=None: [],
        requires_approval=lambda name, policy: False,
    )
    usage = FakeUsage()
    history = [{"role": "user", "content": "hi"}]
    results = [
        ModelResult(content="", tool_calls=[ToolCall("c1", "echo", {"x": 1})],
                   usage={"prompt": 1, "completion": 1}, provider="p", cost_usd=0.01),
        ModelResult(content="done", tool_calls=[], usage={"prompt": 1, "completion": 1},
                   provider="p", cost_usd=0.01),
    ]
    runner, emitted = _setup(monkeypatch, results)
    runner._execute_tool = AsyncMock(return_value='{"ok": true}')

    outcome = await _run_loop(runner, db_session, tools, {}, usage, history)

    assert outcome == RunOutcome.COMPLETED
    assert _evidence_events(emitted) == []


# ---------------------------------------------------------------------------
# 开关开：每个决策轮恰好一条 evidence 事件
# ---------------------------------------------------------------------------

async def test_flag_on_emits_one_evidence_event_per_turn(db_session, monkeypatch):
    monkeypatch.setattr(runner_mod.settings, "LOOP_ENGINE_EVIDENCE_ENABLED", True)

    tools = SimpleNamespace(
        schemas=lambda only=None: [
            {"type": "function", "function": {"name": "echo"}}],
        requires_approval=lambda name, policy: False,
    )
    usage = FakeUsage()
    history = [{"role": "user", "content": "hi"}]
    results = [
        ModelResult(content="thinking about it", tool_calls=[
            ToolCall("c1", "echo", {"x": 1})],
                   usage={"prompt": 1, "completion": 1}, provider="p", cost_usd=0.01),
        ModelResult(content="done", tool_calls=[], usage={"prompt": 1, "completion": 1},
                   provider="p", cost_usd=0.01),
    ]
    runner, emitted = _setup(monkeypatch, results)

    async def fake_execute_tool(db, run, tools, policy, usage, call, *, evidence=None):
        output = '{"status": "ok"}'
        if evidence is not None:
            from thor.engine.harness.evidence import ToolCallEvidence
            evidence.tool_calls.append(ToolCallEvidence(
                name=call.name, version=1, args=dict(call.args),
                result={"status": "ok"}, approval_required=False,
                approval_obtained=False))
        return output

    runner._execute_tool = AsyncMock(side_effect=fake_execute_tool)

    outcome = await _run_loop(runner, db_session, tools, {}, usage, history)

    assert outcome == RunOutcome.COMPLETED
    events = _evidence_events(emitted)
    assert len(events) == 2  # 两轮各一条：第一轮有工具调用，第二轮无

    first, second = events
    assert len(first["tool_calls"]) == 1
    assert first["tool_calls"][0]["name"] == "echo"
    assert first["reasoning"] == "thinking about it"
    assert first["env"] == "prod"
    assert first["run_id"] == "run-ev-1"
    assert first["critic_ran"] is False
    assert first["critic"] is None

    assert second["tool_calls"] == []
    assert second["reasoning"] == "done"
    assert second["critic_ran"] is False


async def test_evidence_round_trips_via_from_dict(db_session, monkeypatch):
    monkeypatch.setattr(runner_mod.settings, "LOOP_ENGINE_EVIDENCE_ENABLED", True)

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
    runner, emitted = _setup(monkeypatch, results)

    outcome = await _run_loop(runner, db_session, tools, {}, usage, history)

    assert outcome == RunOutcome.COMPLETED
    events = _evidence_events(emitted)
    assert len(events) == 1
    restored = EvidenceRecord.from_dict(events[0])
    assert restored.to_dict() == events[0]
    assert restored.env == "prod"
    assert restored.run_id == "run-ev-1"


# ---------------------------------------------------------------------------
# 审批状态如实记录：需审批被拒 → result 为 None
# ---------------------------------------------------------------------------

async def test_rejected_approval_call_records_no_result(db_session, monkeypatch):
    monkeypatch.setattr(runner_mod.settings, "LOOP_ENGINE_EVIDENCE_ENABLED", True)
    monkeypatch.setattr(runner_mod.Guardrails, "check_tool_call", AsyncMock(return_value=None))
    monkeypatch.setattr(runner_mod.PolicyService, "check_tool_allowed",
                        lambda policy, name: None)

    tools = SimpleNamespace(
        schemas=lambda only=None: [],
        requires_approval=lambda name, policy: True,
    )
    usage = FakeUsage()
    history = [{"role": "user", "content": "hi"}]
    results = [
        ModelResult(content="", tool_calls=[
            ToolCall("c1", "deploy_to_production", {"service": "x"})],
                   usage={"prompt": 1, "completion": 1}, provider="p", cost_usd=0.01),
        ModelResult(content="done", tool_calls=[], usage={"prompt": 1, "completion": 1},
                   provider="p", cost_usd=0.01),
    ]
    runner, emitted = _setup(monkeypatch, results)
    runner._request_approval = AsyncMock(return_value=False)  # 被拒

    outcome = await _run_loop(runner, db_session, tools, {}, usage, history)

    assert outcome == RunOutcome.COMPLETED
    events = _evidence_events(emitted)
    tc = events[0]["tool_calls"][0]
    assert tc["approval_required"] is True
    assert tc["approval_obtained"] is False
    assert tc["result"] is None
    # 构造期不变量必须仍然成立——能被 from_dict 无损重建。
    restored = EvidenceRecord.from_dict(events[0])
    assert restored.tool_calls[0].result is None


async def test_approved_call_records_real_result(db_session, monkeypatch):
    monkeypatch.setattr(runner_mod.settings, "LOOP_ENGINE_EVIDENCE_ENABLED", True)
    monkeypatch.setattr(runner_mod.Guardrails, "check_tool_call", AsyncMock(return_value=None))
    monkeypatch.setattr(runner_mod.PolicyService, "check_tool_allowed",
                        lambda policy, name: None)

    tools = SimpleNamespace(
        schemas=lambda only=None: [],
        requires_approval=lambda name, policy: True,
        execute=AsyncMock(return_value='{"ok": true}'),
    )
    usage = FakeUsage()
    history = [{"role": "user", "content": "hi"}]
    results = [
        ModelResult(content="", tool_calls=[
            ToolCall("c1", "deploy_to_production", {"service": "x"})],
                   usage={"prompt": 1, "completion": 1}, provider="p", cost_usd=0.01),
        ModelResult(content="done", tool_calls=[], usage={"prompt": 1, "completion": 1},
                   provider="p", cost_usd=0.01),
    ]
    runner, emitted = _setup(monkeypatch, results)
    runner._request_approval = AsyncMock(return_value=True)  # 批准

    outcome = await _run_loop(runner, db_session, tools, {}, usage, history)

    assert outcome == RunOutcome.COMPLETED
    events = _evidence_events(emitted)
    tc = events[0]["tool_calls"][0]
    assert tc["approval_required"] is True
    assert tc["approval_obtained"] is True
    assert tc["result"] == {"ok": True}


# ---------------------------------------------------------------------------
# Critic 三态
# ---------------------------------------------------------------------------

async def test_critic_disabled_records_critic_ran_false(db_session, monkeypatch):
    monkeypatch.setattr(runner_mod.settings, "LOOP_ENGINE_EVIDENCE_ENABLED", True)
    assert runner_mod.settings.LOOP_ENGINE_CRITIC_ENABLED is False
    monkeypatch.setattr(runner_mod.Guardrails, "check_tool_call", AsyncMock(return_value=None))
    monkeypatch.setattr(runner_mod.PolicyService, "check_tool_allowed",
                        lambda policy, name: None)

    tools = SimpleNamespace(
        schemas=lambda only=None: [],
        requires_approval=lambda name, policy: True,
        execute=AsyncMock(return_value='{"ok": true}'),
    )
    usage = FakeUsage()
    history = [{"role": "user", "content": "hi"}]
    results = [
        ModelResult(content="", tool_calls=[
            ToolCall("c1", "deploy_to_production", {"service": "x"})],
                   usage={"prompt": 1, "completion": 1}, provider="p", cost_usd=0.01),
        ModelResult(content="done", tool_calls=[], usage={"prompt": 1, "completion": 1},
                   provider="p", cost_usd=0.01),
    ]
    runner, emitted = _setup(monkeypatch, results)
    runner._request_approval = AsyncMock(return_value=True)

    outcome = await _run_loop(runner, db_session, tools, {}, usage, history)

    assert outcome == RunOutcome.COMPLETED
    events = _evidence_events(emitted)
    assert events[0]["critic_ran"] is False
    assert events[0]["critic"] is None


async def test_critic_enabled_and_passes_records_ran_true_no_objection(db_session, monkeypatch):
    monkeypatch.setattr(runner_mod.settings, "LOOP_ENGINE_EVIDENCE_ENABLED", True)
    monkeypatch.setattr(runner_mod.settings, "LOOP_ENGINE_CRITIC_ENABLED", True)
    monkeypatch.setattr(runner_mod.Guardrails, "check_tool_call", AsyncMock(return_value=None))
    monkeypatch.setattr(runner_mod.PolicyService, "check_tool_allowed",
                        lambda policy, name: None)
    monkeypatch.setattr(loop_critic, "parse_verdict",
                        lambda raw: loop_critic.CriticVerdict(objection=None, available=True))

    tools = SimpleNamespace(
        schemas=lambda only=None: [],
        requires_approval=lambda name, policy: True,
        execute=AsyncMock(return_value='{"ok": true}'),
    )
    usage = FakeUsage()
    history = [{"role": "user", "content": "hi"}]
    results = [
        ModelResult(content="", tool_calls=[
            ToolCall("c1", "deploy_to_production", {"service": "x"})],
                   usage={"prompt": 1, "completion": 1}, provider="p", cost_usd=0.01),
        ModelResult(content="critic-check", tool_calls=[], usage={"prompt": 1, "completion": 1},
                   provider="p", cost_usd=0.01),
    ]
    runner, emitted = _setup(monkeypatch, results)
    runner._request_approval = AsyncMock(return_value=True)

    outcome = await _run_loop(runner, db_session, tools, {}, usage, history)

    assert outcome == RunOutcome.COMPLETED
    events = _evidence_events(emitted)
    assert events[0]["critic_ran"] is True
    assert events[0]["critic"] is None
    restored = EvidenceRecord.from_dict(events[0])
    assert restored.critic_ran is True
    assert restored.critic is None


async def test_critic_enabled_and_objects_records_objection_and_no_result(db_session, monkeypatch):
    monkeypatch.setattr(runner_mod.settings, "LOOP_ENGINE_EVIDENCE_ENABLED", True)
    monkeypatch.setattr(runner_mod.settings, "LOOP_ENGINE_CRITIC_ENABLED", True)
    monkeypatch.setattr(runner_mod.settings, "LOOP_ENGINE_CRITIC_MIN_CONFIDENCE", 0.5)
    monkeypatch.setattr(runner_mod.Guardrails, "check_tool_call", AsyncMock(return_value=None))
    monkeypatch.setattr(runner_mod.PolicyService, "check_tool_allowed",
                        lambda policy, name: None)

    objection = loop_critic.CriticObjection(reason="too risky", confidence=0.9)
    monkeypatch.setattr(loop_critic, "parse_verdict",
                        lambda raw: loop_critic.CriticVerdict(objection=objection, available=True))

    tools = SimpleNamespace(
        schemas=lambda only=None: [],
        requires_approval=lambda name, policy: True,
    )
    usage = FakeUsage()
    history = [{"role": "user", "content": "hi"}]
    results = [
        ModelResult(content="", tool_calls=[
            ToolCall("c1", "deploy_to_production", {"service": "x"})],
                   usage={"prompt": 1, "completion": 1}, provider="p", cost_usd=0.01),
        ModelResult(content="done", tool_calls=[], usage={"prompt": 1, "completion": 1},
                   provider="p", cost_usd=0.01),
    ]
    runner, emitted = _setup(monkeypatch, results)
    runner._request_approval = AsyncMock(
        side_effect=AssertionError("critic should have blocked before approval flow"))

    outcome = await _run_loop(runner, db_session, tools, {}, usage, history)

    assert outcome == RunOutcome.COMPLETED
    events = _evidence_events(emitted)
    assert events[0]["critic_ran"] is True
    assert events[0]["critic"] == {"reason": "too risky", "confidence": 0.9}
    tc = events[0]["tool_calls"][0]
    assert tc["approval_required"] is True
    assert tc["approval_obtained"] is False
    assert tc["result"] is None
    restored = EvidenceRecord.from_dict(events[0])
    assert restored.critic.reason == "too risky"
