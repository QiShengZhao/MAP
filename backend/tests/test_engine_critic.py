"""批次F Critic 节点（docs/phase2/plan.md §2.1 交付第2条）。

两层测试：
1. ``agent.engine.loop.critic`` 的纯函数（``should_block``/``parse_verdict``）
   ——不碰 runner，边界条件直接构造 ``CriticVerdict``/JSON 字符串验证。
2. ``Runner._execute_tool`` 的接线——``LOOP_ENGINE_CRITIC_ENABLED`` 开关关闭
   时字节级等价（Critic 完全不被调用），开启时验证「拦下/放行/降级」
   三条路径都有对应的 ``critic.blocked``/``critic.passed``/
   ``critic.unavailable`` 证据事件（对齐 ``harness/evidence.py`` 的
   ``critic_ran`` 三态设计）。
"""
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from thor.domain.models import Run, RunStatus
from thor.engine.harness.evidence import CriticObjection
from thor.engine.loop import critic as loop_critic
from thor.execution import runner as runner_mod
from thor.execution.runner import Runner
from thor.llm_runtime.model_provider import ModelResult


# ---------------------------------------------------------------------------
# 纯函数：should_block
# ---------------------------------------------------------------------------

def test_should_block_false_when_no_objection():
    verdict = loop_critic.CriticVerdict(objection=None, available=True)
    assert loop_critic.should_block(verdict, min_confidence=0.7) is False


def test_should_block_false_when_objection_below_threshold():
    verdict = loop_critic.CriticVerdict(
        objection=CriticObjection(reason="risky", confidence=0.5), available=True)
    assert loop_critic.should_block(verdict, min_confidence=0.7) is False


def test_should_block_true_when_objection_meets_threshold_exactly():
    """边界：置信度恰好等于阈值也算达标（>=，不是 >）。"""
    verdict = loop_critic.CriticVerdict(
        objection=CriticObjection(reason="risky", confidence=0.7), available=True)
    assert loop_critic.should_block(verdict, min_confidence=0.7) is True


def test_should_block_true_when_objection_exceeds_threshold():
    verdict = loop_critic.CriticVerdict(
        objection=CriticObjection(reason="risky", confidence=0.9), available=True)
    assert loop_critic.should_block(verdict, min_confidence=0.7) is True


def test_should_block_false_when_unavailable_even_with_objection_present():
    """不可用态永远不拦——「Critic 坏了」不能被误判成「Critic 反对」。"""
    verdict = loop_critic.CriticVerdict(
        objection=CriticObjection(reason="risky", confidence=0.99), available=False)
    assert loop_critic.should_block(verdict, min_confidence=0.1) is False


# ---------------------------------------------------------------------------
# 纯函数：parse_verdict
# ---------------------------------------------------------------------------

def test_parse_verdict_null_objection_is_available_with_no_objection():
    verdict = loop_critic.parse_verdict(json.dumps({"objection": None, "confidence": 0.0}))
    assert verdict.available is True
    assert verdict.objection is None


def test_parse_verdict_with_objection_round_trips():
    raw = json.dumps({"objection": "amount too large", "confidence": 0.85})
    verdict = loop_critic.parse_verdict(raw)
    assert verdict.available is True
    assert verdict.objection == CriticObjection(reason="amount too large", confidence=0.85)


@pytest.mark.parametrize("raw", [
    "not json at all",
    "[]",
    json.dumps({"objection": "x"}),                      # 缺 confidence
    json.dumps({"objection": "x", "confidence": "high"}),  # confidence 非数值
    json.dumps({"objection": "x", "confidence": 1.5}),     # confidence 越界
    json.dumps({"objection": "", "confidence": 0.9}),      # objection 空串
    json.dumps({"objection": 123, "confidence": 0.9}),     # objection 非字符串
])
def test_parse_verdict_malformed_response_degrades_to_unavailable(raw):
    verdict = loop_critic.parse_verdict(raw)
    assert verdict.available is False
    assert verdict.objection is None


# ---------------------------------------------------------------------------
# Runner._execute_tool 接线
# ---------------------------------------------------------------------------

def _make_run():
    return Run(id="run-critic-1", tenant_id="t1", session_id="s1",
              user_id="u1", status=RunStatus.running)


def _setup(monkeypatch, *, critic_enabled: bool, min_confidence: float = 0.7):
    monkeypatch.setattr(runner_mod.settings, "LOOP_ENGINE_CRITIC_ENABLED", critic_enabled)
    monkeypatch.setattr(runner_mod.settings, "LOOP_ENGINE_CRITIC_MIN_CONFIDENCE", min_confidence)
    monkeypatch.setattr(runner_mod.Guardrails, "check_tool_call", AsyncMock(return_value=None))
    monkeypatch.setattr(runner_mod.PolicyService, "check_tool_allowed",
                        lambda policy, name: None)
    monkeypatch.setattr(runner_mod.BillingService, "get_tenant_newapi_token",
                        AsyncMock(return_value=""))

    runner = Runner("t1", "run-critic-1")
    runner._loop_ctx = {"current": SimpleNamespace(model="gpt-4o")}
    emitted = []

    async def capture_emit(db, type_, payload):
        emitted.append((type_, payload))

    runner.emit = capture_emit
    return runner, emitted


def _make_tools(requires_approval: bool):
    return SimpleNamespace(
        requires_approval=lambda name, policy: requires_approval,
        execute=AsyncMock(return_value='{"ok": true}'),
    )


async def test_flag_off_critic_never_called_even_for_high_risk_tool(db_session, monkeypatch):
    """开关默认关：需要审批的高风险调用也不该碰 ModelRouter——
    字节级等价于关闭 Critic 之前的现状。"""
    runner, emitted = _setup(monkeypatch, critic_enabled=False)
    monkeypatch.setattr(runner_mod, "ModelRouter",
                        SimpleNamespace(get=lambda: (_ for _ in ()).throw(
                            AssertionError("ModelRouter must not be touched"))))
    runner._request_approval = AsyncMock(return_value=True)

    tools = _make_tools(requires_approval=True)
    call = SimpleNamespace(id="c1", name="risky_action", args={"amount": 100})
    run = _make_run()

    out = await runner._execute_tool(db_session, run, tools, {}, SimpleNamespace(
        add_tool_call=lambda *a, **k: None), call)

    assert json.loads(out) == {"ok": True}
    tools.execute.assert_awaited_once()
    assert not any(t.startswith("critic.") for t, _ in emitted)


async def test_low_risk_call_skips_critic_even_when_flag_on(db_session, monkeypatch):
    """不需审批的普通调用不该走 Critic（不加延迟）——只有
    ``tools.requires_approval`` 为 True 的高风险调用才过闸。"""
    runner, emitted = _setup(monkeypatch, critic_enabled=True)
    monkeypatch.setattr(runner_mod, "ModelRouter",
                        SimpleNamespace(get=lambda: (_ for _ in ()).throw(
                            AssertionError("ModelRouter must not be touched for low-risk call"))))

    tools = _make_tools(requires_approval=False)
    call = SimpleNamespace(id="c1", name="echo", args={"x": 1})
    run = _make_run()

    out = await runner._execute_tool(db_session, run, tools, {}, SimpleNamespace(
        add_tool_call=lambda *a, **k: None), call)

    assert json.loads(out) == {"ok": True}
    tools.execute.assert_awaited_once()
    assert not any(t.startswith("critic.") for t, _ in emitted)


async def test_critic_blocks_high_confidence_objection_before_execution(db_session, monkeypatch):
    runner, emitted = _setup(monkeypatch, critic_enabled=True, min_confidence=0.7)
    fake_result = ModelResult(content=json.dumps(
        {"objection": "amount exceeds normal range", "confidence": 0.9}))
    monkeypatch.setattr(runner_mod, "ModelRouter", SimpleNamespace(
        get=lambda: SimpleNamespace(chat=AsyncMock(return_value=fake_result))))
    runner._request_approval = AsyncMock(
        side_effect=AssertionError("approval flow must not run once critic blocks"))

    tools = _make_tools(requires_approval=True)
    call = SimpleNamespace(id="c1", name="risky_action", args={"amount": 999999})
    run = _make_run()

    out = await runner._execute_tool(db_session, run, tools, {}, SimpleNamespace(
        add_tool_call=lambda *a, **k: None), call)

    parsed = json.loads(out)
    assert "blocked by critic" in parsed["error"]
    assert "amount exceeds normal range" in parsed["error"]
    tools.execute.assert_not_called()
    blocked = [p for t, p in emitted if t == "critic.blocked"]
    assert blocked and blocked[0]["reason"] == "amount exceeds normal range"
    assert blocked[0]["confidence"] == 0.9
    assert not any(t == "critic.passed" for t, _ in emitted)


async def test_critic_passes_low_confidence_objection_and_proceeds_to_approval(db_session, monkeypatch):
    runner, emitted = _setup(monkeypatch, critic_enabled=True, min_confidence=0.7)
    fake_result = ModelResult(content=json.dumps(
        {"objection": "slightly unusual", "confidence": 0.3}))
    monkeypatch.setattr(runner_mod, "ModelRouter", SimpleNamespace(
        get=lambda: SimpleNamespace(chat=AsyncMock(return_value=fake_result))))
    runner._request_approval = AsyncMock(return_value=True)

    tools = _make_tools(requires_approval=True)
    call = SimpleNamespace(id="c1", name="risky_action", args={"amount": 100})
    run = _make_run()

    out = await runner._execute_tool(db_session, run, tools, {}, SimpleNamespace(
        add_tool_call=lambda *a, **k: None), call)

    assert json.loads(out) == {"ok": True}
    tools.execute.assert_awaited_once()
    runner._request_approval.assert_awaited_once()
    passed = [p for t, p in emitted if t == "critic.passed"]
    assert passed and passed[0] == {"name": "risky_action", "critic_ran": True}


async def test_critic_no_objection_passes_and_proceeds_to_approval(db_session, monkeypatch):
    runner, emitted = _setup(monkeypatch, critic_enabled=True)
    fake_result = ModelResult(content=json.dumps({"objection": None, "confidence": 0.0}))
    monkeypatch.setattr(runner_mod, "ModelRouter", SimpleNamespace(
        get=lambda: SimpleNamespace(chat=AsyncMock(return_value=fake_result))))
    runner._request_approval = AsyncMock(return_value=True)

    tools = _make_tools(requires_approval=True)
    call = SimpleNamespace(id="c1", name="risky_action", args={})
    run = _make_run()

    await runner._execute_tool(db_session, run, tools, {}, SimpleNamespace(
        add_tool_call=lambda *a, **k: None), call)

    tools.execute.assert_awaited_once()
    assert any(t == "critic.passed" for t, _ in emitted)


async def test_critic_model_call_failure_degrades_and_allows_execution(db_session, monkeypatch):
    """模型调用抛异常（超时/限流/провайдер 故障）——Critic 故障绝不能拖垮
    主流程：降级放行，照常走审批，且留痕 critic.unavailable。"""
    runner, emitted = _setup(monkeypatch, critic_enabled=True)
    monkeypatch.setattr(runner_mod, "ModelRouter", SimpleNamespace(
        get=lambda: SimpleNamespace(chat=AsyncMock(
            side_effect=RuntimeError("provider unreachable")))))
    runner._request_approval = AsyncMock(return_value=True)

    tools = _make_tools(requires_approval=True)
    call = SimpleNamespace(id="c1", name="risky_action", args={})
    run = _make_run()

    out = await runner._execute_tool(db_session, run, tools, {}, SimpleNamespace(
        add_tool_call=lambda *a, **k: None), call)

    assert json.loads(out) == {"ok": True}
    tools.execute.assert_awaited_once()
    runner._request_approval.assert_awaited_once()
    assert any(t == "critic.unavailable" for t, _ in emitted)
    assert not any(t in ("critic.blocked", "critic.passed") for t, _ in emitted)


async def test_critic_malformed_json_response_degrades_and_allows_execution(db_session, monkeypatch):
    """模型响应不是合法 JSON——按「模型不可用」降级，而不是当成「无异议
    放行」悄悄吞掉——两者对审计而言必须可区分（critic.unavailable）。"""
    runner, emitted = _setup(monkeypatch, critic_enabled=True)
    fake_result = ModelResult(content="not a json object")
    monkeypatch.setattr(runner_mod, "ModelRouter", SimpleNamespace(
        get=lambda: SimpleNamespace(chat=AsyncMock(return_value=fake_result))))
    runner._request_approval = AsyncMock(return_value=True)

    tools = _make_tools(requires_approval=True)
    call = SimpleNamespace(id="c1", name="risky_action", args={})
    run = _make_run()

    out = await runner._execute_tool(db_session, run, tools, {}, SimpleNamespace(
        add_tool_call=lambda *a, **k: None), call)

    assert json.loads(out) == {"ok": True}
    tools.execute.assert_awaited_once()
    assert any(t == "critic.unavailable" for t, _ in emitted)
