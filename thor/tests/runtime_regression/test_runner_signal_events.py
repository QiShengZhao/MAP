"""三期 3A5 · 信号补齐（docs/phase3/batch3A-plan.md §7）。

四类接线，四组测试：

1. ``retrieval.result``：memory_search 这个 tool.call 的结果解析出召回
   条目数/ids/分数，紧随 ``tool.result`` 之后落一条事件（``Runner.
   _execute_tool``/``_emit_retrieval_result``）。
2. ``model.call``：每次真实模型调用完成后落一条事件，tokens_in/out/
   cost_usd/latency_ms/model 落真值；跨轮汇总要与 ``UsageMeter.add_tokens``
   累计出的 ``Run.usage`` 口径一致（batch3A-plan.md §7 约定的对账）。
3. ``env``：``Runner.emit``/``WorkflowEngine._emit`` 在 ``EVENT_BUS=kafka``
   时显式把 ``env="prod"`` 传给 ``build_run_event``（3A0-3 冻结记录把这个
   接线列为 ``EVENT_SCHEMA_V3_ENABLED`` 生产开启的前置条件）。
4. ``saga.compensation.completed|failed``（转-1）：事件本身在批次F已经
   落地，这里补的是 payload 里的 ``run_id``/``result`` 两个字段——没有
   它们，下游拼不出「按 run/工具维度的补偿成功率」。

以及 ``trajectory_archive.py`` 的两处配套改动（3A5-2 + 5）：
tool_version 改接统一工具注册表、retrieval.result/model.call 进 step
白名单（model.delta 依旧排除）。

复用 ``test_runner_loop_engine.py`` 已经验证过的 ``_agent_loop`` 测试
脚手架（FakeUsage/FakeRouter/FakeAgents/_setup）与 ``test_workflow_saga.py``
的 ``wf_env``/``make_workflow``/``run_workflow`` 脚手架——只测新增接线，
不重新验证已经被覆盖的子系统。
"""
import logging
from types import SimpleNamespace
from unittest.mock import AsyncMock

from sqlalchemy import select

from thor.runtime.tools import ToolDef, ToolRegistry as LegacyToolRegistry
from thor.domain.models import Run, RunEvent, RunStatus
from thor.execution import runner as runner_mod
from thor.execution.runner import Runner, RunOutcome
from thor.llm_runtime.model_provider import ModelResult, ToolCall

from thor.tests.runtime_regression.workflow_helpers import TENANT, make_workflow, run_workflow, wf_env  # noqa: F401


# ============================================================================
# 共享脚手架（同 test_runner_loop_engine.py / test_runner_evidence.py）
# ============================================================================

class FakeUsage:
    """UsageMeter 的最小替身：忠实复刻 add_tokens/snapshot 的累计口径，
    供「model.call 汇总 == Run.usage」的对账测试直接比对。"""

    def __init__(self):
        self.cost_usd = 0.0
        self.tokens = {"prompt": 0, "completion": 0}
        self.tool_calls: dict[str, int] = {}

    def add_tokens(self, usage, model="", provider="", cost_usd=0.0):
        self.tokens["prompt"] += usage.get("prompt", 0)
        self.tokens["completion"] += usage.get("completion", 0)
        self.cost_usd += cost_usd

    async def check_token_quota(self, policy):
        return None

    def add_tool_call(self, name):
        self.tool_calls[name] = self.tool_calls.get(name, 0) + 1

    def snapshot(self):
        return {"cost_usd": self.cost_usd, "tokens": dict(self.tokens),
                "tool_calls": dict(self.tool_calls)}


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
    return Run(id="run-sig-1", tenant_id="t1", session_id="s1",
              user_id="u1", status=RunStatus.running)


def _setup(monkeypatch, results):
    runner = Runner("t1", "run-sig-1", "ws1")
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


def _no_op_tools():
    return SimpleNamespace(
        schemas=lambda only=None: [],
        requires_approval=lambda name, policy: False,
    )


# ============================================================================
# 1. model.call：每次真实模型调用后落事件，字段与 Run.usage 同源同值
# ============================================================================

async def test_model_call_emitted_with_full_field_set(db_session, monkeypatch):
    usage = FakeUsage()
    history = [{"role": "user", "content": "hi"}]
    results = [
        ModelResult(content="done", tool_calls=[],
                   usage={"prompt": 120, "completion": 40}, provider="p1",
                   cost_usd=0.0123),
    ]
    runner, emitted = _setup(monkeypatch, results)

    outcome = await _run_loop(runner, db_session, _no_op_tools(), {}, usage, history)

    assert outcome == RunOutcome.COMPLETED
    calls = [p for t, p in emitted if t == "model.call"]
    assert len(calls) == 1
    call = calls[0]
    assert call["model"] == "gpt-4o"
    assert call["provider"] == "p1"
    assert call["tokens_in"] == 120
    assert call["tokens_out"] == 40
    assert call["cost_usd"] == 0.0123
    assert isinstance(call["latency_ms"], int) and call["latency_ms"] >= 0


async def test_model_call_reconciles_with_usage_snapshot_across_turns(
        db_session, monkeypatch):
    """batch3A-plan.md §7 约定：「step 成本以 model.call 聚合为准，run 级
    Run.usage 口径不变（对账测试覆盖两口径一致性）」——两轮模型调用后，把
    全部 model.call 事件的 tokens_in/out/cost_usd 加总，应与
    UsageMeter.add_tokens 累计出的快照逐项相等：两条路径吃的是同一个
    ``result`` 对象里的同一批数值，不是各自重新计算。"""
    usage = FakeUsage()
    history = [{"role": "user", "content": "hi"}]
    results = [
        ModelResult(content="", tool_calls=[ToolCall("c1", "echo", {})],
                   usage={"prompt": 100, "completion": 20}, provider="p1",
                   cost_usd=0.01),
        ModelResult(content="done", tool_calls=[],
                   usage={"prompt": 80, "completion": 30}, provider="p1",
                   cost_usd=0.02),
    ]
    runner, emitted = _setup(monkeypatch, results)
    runner._execute_tool = AsyncMock(return_value="ok")

    outcome = await _run_loop(runner, db_session, _no_op_tools(), {}, usage, history)

    assert outcome == RunOutcome.COMPLETED
    calls = [p for t, p in emitted if t == "model.call"]
    assert len(calls) == 2

    total_tokens_in = sum(c["tokens_in"] for c in calls)
    total_tokens_out = sum(c["tokens_out"] for c in calls)
    total_cost = round(sum(c["cost_usd"] for c in calls), 6)

    snap = usage.snapshot()
    assert total_tokens_in == snap["tokens"]["prompt"] == 180
    assert total_tokens_out == snap["tokens"]["completion"] == 50
    assert total_cost == round(snap["cost_usd"], 6) == 0.03


async def test_run_sub_agent_emits_model_call(db_session, monkeypatch):
    runner = Runner("t1", "run-sig-1", "ws1")
    emitted = []

    async def capture_emit(db, type_, payload):
        emitted.append((type_, payload))

    runner.emit = capture_emit
    monkeypatch.setattr(runner_mod, "ModelRouter", SimpleNamespace(
        get=lambda: FakeRouter([
            ModelResult(content="answer", tool_calls=[],
                       usage={"prompt": 10, "completion": 5},
                       provider="p2", cost_usd=0.001),
        ])))
    monkeypatch.setattr(runner_mod.BillingService, "get_tenant_newapi_token",
                        AsyncMock(return_value=""))
    monkeypatch.setattr(runner_mod.BillingService, "check_monthly_quota",
                        AsyncMock(return_value=True))

    tools = SimpleNamespace(schemas=lambda only=None: [])
    usage = FakeUsage()
    agent = SimpleNamespace(name="helper", model="gpt-4o-mini",
                            instructions="help", tool_names=[])

    answer = await runner._run_sub_agent(db_session, agent, tools, {}, usage,
                                         "what is up?")

    assert answer == "answer"
    calls = [p for t, p in emitted if t == "model.call"]
    assert len(calls) == 1
    assert calls[0]["model"] == "gpt-4o-mini"
    assert calls[0]["tokens_in"] == 10 and calls[0]["tokens_out"] == 5
    assert calls[0]["cost_usd"] == 0.001


# ============================================================================
# 2. retrieval.result：memory_search 的 tool.result 之后紧跟检索信号事件
# ============================================================================

def _memory_search_call(call_id="m1", query="pricing history"):
    return SimpleNamespace(id=call_id, name="memory_search",
                           args={"query": query})


async def test_retrieval_result_follows_tool_result_with_ids_and_scores(
        db_session):
    run = SimpleNamespace(session_id="s1", user_id="u1")
    call = _memory_search_call()
    tools = SimpleNamespace(
        requires_approval=lambda name, policy: False,
        execute=AsyncMock(return_value=
            '[{"id": "mem-1", "confidence": 0.9}, '
            '{"id": "mem-2", "confidence": 0.4}]'),
    )
    policy = SimpleNamespace(allowed_tools=[])
    usage = SimpleNamespace(add_tool_call=lambda *a, **k: None)
    runner = Runner("t1", "run-sig-1", "ws1")
    emitted = []

    async def capture_emit(db, type_, payload):
        emitted.append((type_, payload))

    runner.emit = capture_emit

    out = await runner._execute_tool(db_session, run, tools, policy, usage, call)

    assert out.startswith("[")
    types = [t for t, _ in emitted]
    assert types.count("tool.result") == 1
    assert types.count("retrieval.result") == 1
    # 紧随 tool.result 之后。
    assert types.index("retrieval.result") == types.index("tool.result") + 1

    r = [p for t, p in emitted if t == "retrieval.result"][0]
    assert r["count"] == 2
    assert r["memory_ids"] == ["mem-1", "mem-2"]
    assert r["scores"] == [0.9, 0.4]
    assert r["query"] == "pricing history"
    assert r["tool_call_id"] == "m1"
    assert r["cached"] is False


async def test_retrieval_result_emitted_on_cache_hit_too(db_session):
    run = SimpleNamespace(session_id="s1", user_id="u1")
    call = _memory_search_call(call_id="m2")
    runner = Runner("t1", "run-sig-1", "ws1")
    runner._tool_results = {"m2": '[{"id": "mem-9", "confidence": 0.7}]'}
    tools = SimpleNamespace(
        requires_approval=lambda name, policy: False,
        execute=AsyncMock(side_effect=AssertionError("must not re-execute")),
    )
    policy = SimpleNamespace(allowed_tools=[])
    usage = SimpleNamespace(add_tool_call=lambda *a, **k: None)
    emitted = []

    async def capture_emit(db, type_, payload):
        emitted.append((type_, payload))

    runner.emit = capture_emit

    out = await runner._execute_tool(db_session, run, tools, policy, usage, call)

    assert out == '[{"id": "mem-9", "confidence": 0.7}]'
    retrieval_events = [p for t, p in emitted if t == "retrieval.result"]
    assert len(retrieval_events) == 1
    assert retrieval_events[0]["cached"] is True
    assert retrieval_events[0]["memory_ids"] == ["mem-9"]


async def test_non_memory_tool_does_not_emit_retrieval(db_session):
    run = SimpleNamespace(session_id="s1", user_id="u1")
    call = SimpleNamespace(id="c1", name="echo", args={"x": 1})
    tools = SimpleNamespace(
        requires_approval=lambda name, policy: False,
        execute=AsyncMock(return_value='{"ok": true}'),
    )
    policy = SimpleNamespace(allowed_tools=[])
    usage = SimpleNamespace(add_tool_call=lambda *a, **k: None)
    runner = Runner("t1", "run-sig-1", "ws1")
    emitted = []

    async def capture_emit(db, type_, payload):
        emitted.append((type_, payload))

    runner.emit = capture_emit

    await runner._execute_tool(db_session, run, tools, policy, usage, call)

    assert not any(t == "retrieval.result" for t, _ in emitted)


async def test_retrieval_result_skipped_when_output_is_not_a_list(db_session):
    """输出形状不是列表（比如一个 error dict）时 _parse_retrieval_result
    返回 None，调用方据此跳过 emit——不产生一条假装有检索结果的事件。"""
    run = SimpleNamespace(session_id="s1", user_id="u1")
    call = SimpleNamespace(id="c1", name="memory_search", args={"query": "x"})
    tools = SimpleNamespace(
        requires_approval=lambda name, policy: False,
        execute=AsyncMock(return_value='{"error": "search backend down"}'),
    )
    policy = SimpleNamespace(allowed_tools=[])
    usage = SimpleNamespace(add_tool_call=lambda *a, **k: None)
    runner = Runner("t1", "run-sig-1", "ws1")
    emitted = []

    async def capture_emit(db, type_, payload):
        emitted.append((type_, payload))

    runner.emit = capture_emit

    await runner._execute_tool(db_session, run, tools, policy, usage, call)

    assert not any(t == "retrieval.result" for t, _ in emitted)


# ============================================================================
# 3. env：Runner.emit / WorkflowEngine._emit 在 EVENT_BUS=kafka 时显式传
#    env="prod" 给 build_run_event
# ============================================================================

async def test_runner_emit_passes_env_prod_to_build_run_event(
        db_session, monkeypatch):
    import thor.data.eventbus.bus as bus_mod

    captured = {}

    def fake_build_run_event(**kwargs):
        captured.update(kwargs)
        return {"event_id": "e1", "run_id": kwargs["run_id"],
               "tenant_id": kwargs["tenant_id"], "seq": kwargs["seq"],
               "event_type": kwargs["event_type"], "payload": "{}"}

    async def fake_publish(event):
        return None

    monkeypatch.setattr(bus_mod, "build_run_event", fake_build_run_event)
    monkeypatch.setattr(bus_mod, "publish_run_event", fake_publish)
    monkeypatch.setattr(runner_mod.settings, "EVENT_BUS", "kafka")

    runner = Runner("t1", "run-env-1", "ws1")
    await runner.emit(db_session, "tool.call", {"name": "echo"})
    assert captured == {}
    await runner._commit(db_session)

    assert captured.get("env") == "prod"


async def test_workflow_emit_passes_env_prod_to_build_run_event(
        db_session, monkeypatch):
    import thor.data.eventbus.bus as bus_mod
    from thor.execution import workflow as workflow_mod

    captured = {}

    def fake_build_run_event(**kwargs):
        captured.update(kwargs)
        return {"event_id": "e1", "run_id": kwargs["run_id"],
               "tenant_id": kwargs["tenant_id"], "seq": kwargs["seq"],
               "event_type": kwargs["event_type"], "payload": "{}"}

    async def fake_publish(event):
        return None

    monkeypatch.setattr(bus_mod, "build_run_event", fake_build_run_event)
    monkeypatch.setattr(bus_mod, "publish_run_event", fake_publish)
    monkeypatch.setattr(workflow_mod.settings, "EVENT_BUS", "kafka")

    engine = workflow_mod.WorkflowEngine("t1", "wfrun-env-1")
    await engine._emit(db_session, "workflow.started", {"workflow_id": "wf1"})

    assert captured.get("env") == "prod"


# ============================================================================
# 4. saga.compensation.completed|failed 补 run_id/result 字段（转-1）
# ============================================================================

def _register_tool(name, handler):
    LegacyToolRegistry._tools[name] = ToolDef(
        name, {"name": name, "description": "", "parameters": {}}, handler)


def _unregister_tool(name):
    LegacyToolRegistry._tools.pop(name, None)


async def _run_event_rows(env, run_id):
    async with env.factory() as db:
        rows = (await db.execute(
            select(RunEvent).where(RunEvent.run_id == run_id)
            .order_by(RunEvent.seq))).scalars().all()
    return rows


async def test_saga_completed_event_carries_run_id_and_result(wf_env):
    env = wf_env

    async def _charge(ctx, amount):
        return {"amount": amount}

    async def _refund(ctx, amount):
        return {"refunded": amount}

    async def _ship(ctx):
        raise RuntimeError("carrier down")

    for name, fn in [("sig_charge", _charge), ("sig_refund", _refund),
                     ("sig_ship", _ship)]:
        _register_tool(name, fn)
    try:
        wf = await make_workflow(env.factory, "sig-saga-completed", nodes=[
            {"compensate_on_failure": True},
            {"id": "charge", "name": "扣款", "type": "tool",
             "tool_name": "sig_charge", "args": {"amount": 100},
             "compensation": {"tool": "sig_refund",
                              "args": {"amount": "{{charge.output.amount}}"}}},
            {"id": "ship", "name": "发货", "type": "tool",
             "tool_name": "sig_ship"},
        ], edges=[{"from": "charge", "to": "ship"}])

        outcome, run, _nodes = await run_workflow(env, wf)
        assert outcome == "failed"

        rows = await _run_event_rows(env, run.id)
        completed = [r for r in rows if r.type == "saga.compensation.completed"]
        assert len(completed) == 1
        payload = completed[0].payload
        assert payload["run_id"] == run.id
        assert payload["node"] == "charge"
        assert payload["tool"] == "sig_refund"
        assert payload["result"] == '{"refunded": 100}'
    finally:
        for name in ("sig_charge", "sig_refund", "sig_ship"):
            _unregister_tool(name)


async def test_saga_failed_event_carries_run_id_and_result(wf_env):
    env = wf_env

    async def _a(ctx):
        return {"v": 1}

    async def _comp_a_fails(ctx):
        raise RuntimeError("refund api down")

    async def _boom(ctx):
        raise RuntimeError("boom")

    for name, fn in [("sig_a", _a), ("sig_comp_a", _comp_a_fails),
                     ("sig_boom", _boom)]:
        _register_tool(name, fn)
    try:
        wf = await make_workflow(env.factory, "sig-saga-failed", nodes=[
            {"compensate_on_failure": True},
            {"id": "a", "name": "A", "type": "tool", "tool_name": "sig_a",
             "compensation": {"tool": "sig_comp_a"}},
            {"id": "b", "name": "B", "type": "tool", "tool_name": "sig_boom"},
        ], edges=[{"from": "a", "to": "b"}])

        outcome, run, _nodes = await run_workflow(env, wf)
        assert outcome == "failed"

        rows = await _run_event_rows(env, run.id)
        failed = [r for r in rows if r.type == "saga.compensation.failed"]
        assert len(failed) == 1
        payload = failed[0].payload
        assert payload["run_id"] == run.id
        assert payload["node"] == "a"
        assert payload["tool"] == "sig_comp_a"
        # 补偿 handler 抛的异常先被旧注册表 ToolRegistry.execute() 捕获、
        # 转成 {"error": ...} 的 JSON 输出（不是让异常直接冒出来）；
        # _run_saga_compensation 认出这个形状后才二次 raise RuntimeError。
        # result 字段落的是这个真实工具输出，不是 None——这正是它比只有
        # "error" 字段更有诊断价值的地方（工具自己怎么说 vs 编排层怎么判）。
        assert payload["result"] == '{"error": "refund api down"}'
        assert "refund api down" in payload["error"]
    finally:
        for name in ("sig_a", "sig_comp_a", "sig_boom"):
            _unregister_tool(name)


async def test_saga_failed_result_is_none_when_render_fails_before_tool_call(
        wf_env):
    """异常发生在真正调用补偿工具之前（模板引用的字段在上游输出里不存在
    ->渲染出的 JSON 解析失败）——output 从未被赋值，result 如实落 None，
    不应该在这里踩到"引用未绑定变量"的 UnboundLocalError（这正是
    _run_saga_compensation 里把 ``output`` 提前初始化为 None 这行要防的
    情形）。"""
    env = wf_env

    async def _a(ctx):
        return {"v": 1}

    async def _comp_a(ctx, **kw):
        return {"ok": True}

    async def _boom(ctx):
        raise RuntimeError("boom")

    for name, fn in [("sig_a2", _a), ("sig_comp_a2", _comp_a),
                     ("sig_boom2", _boom)]:
        _register_tool(name, fn)
    try:
        wf = await make_workflow(env.factory, "sig-saga-render-fail", nodes=[
            {"compensate_on_failure": True},
            {"id": "a", "name": "A", "type": "tool", "tool_name": "sig_a2",
             "compensation": {
                 "tool": "sig_comp_a2",
                 # a 的真实输出是 {"v": 1}，没有 does_not_exist 字段——
                 # render_template 在 json_mode 下把它替换成不带引号的
                 # "[missing:...]"，json.loads 解析这段 JSON 时会抛
                 # JSONDecodeError，发生在调用 sig_comp_a2 之前。
                 "args": {"missing": "{{a.output.does_not_exist}}"}}},
            {"id": "b", "name": "B", "type": "tool", "tool_name": "sig_boom2"},
        ], edges=[{"from": "a", "to": "b"}])

        outcome, run, _nodes = await run_workflow(env, wf)
        assert outcome == "failed"

        rows = await _run_event_rows(env, run.id)
        failed = [r for r in rows if r.type == "saga.compensation.failed"]
        assert len(failed) == 1
        payload = failed[0].payload
        assert payload["run_id"] == run.id
        assert payload["node"] == "a"
        assert payload["result"] is None
    finally:
        for name in ("sig_a2", "sig_comp_a2", "sig_boom2"):
            _unregister_tool(name)


# ============================================================================
# 5. trajectory_archive.py：tool_version 接统一注册表（3A5-2）
# ============================================================================

def test_tool_version_resolves_from_unified_registry(monkeypatch):
    from thor.engine.contracts import ApprovalRule, ToolSpec
    from thor.engine.registry import ToolRegistry as UnifiedRegistry
    from thor.intelligence import trajectory_archive as ta

    registry = UnifiedRegistry()
    registry.register(ToolSpec(
        name="platform.memory.search", version=3, domain="platform",
        description="test", input_schema={"type": "object"},
        output_schema={"type": "array"}, risk="low",
        approval=ApprovalRule.never(), reversibility="reversible",
        idempotency_key="{run_id}:{tool_call_id}"))
    monkeypatch.setattr(
        ta, "_unified_registry",
        lambda: (registry, {"memory_search": "platform.memory.search"}))

    assert ta._tool_version("memory_search") == 3
    # 事件里已经是统一名的情形（同 memory_ids 两个名字都收的理由）也要
    # 能查到——不依赖 legacy_name_map 才能命中。
    assert ta._tool_version("platform.memory.search") == 3


def test_tool_version_falls_back_to_1_and_logs_debug_when_unknown(
        monkeypatch):
    from thor.engine.registry import ToolRegistry as UnifiedRegistry
    from thor.intelligence import trajectory_archive as ta

    monkeypatch.setattr(ta, "_unified_registry",
                        lambda: (UnifiedRegistry(), {}))

    # 不用 caplog：它依赖记录传播到 root 上 pytest 装的 handler，全量套件里
    # 会被别处的 logging 全局状态污染（实测本例整套跑时 records 为空、单跑
    # 与窄组合都正常）。自挂 handler 到目标 logger + 临时清掉全局 disable，
    # 断言就只依赖本模块自己的行为，与套件顺序无关。
    records: list[logging.LogRecord] = []

    class _Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    lg = logging.getLogger("trajectory-archive")
    handler = _Capture(level=logging.DEBUG)
    prev_level, prev_disabled = lg.level, lg.disabled
    prev_global = logging.root.manager.disable
    lg.addHandler(handler)
    lg.setLevel(logging.DEBUG)
    lg.disabled = False
    logging.disable(logging.NOTSET)
    try:
        version = ta._tool_version("commerce.sku.nonexistent")
    finally:
        lg.removeHandler(handler)
        lg.setLevel(prev_level)
        lg.disabled = prev_disabled
        logging.disable(prev_global)

    assert version == 1
    assert any("tool_version lookup failed" in r.getMessage()
               for r in records)


def test_tool_version_empty_name_short_circuits(monkeypatch):
    """空字符串直接回落，不该为了一个空名字去装配整张注册表。"""
    from thor.intelligence import trajectory_archive as ta

    def boom():
        raise AssertionError("must not build registry for an empty name")

    monkeypatch.setattr(ta, "_unified_registry", boom)
    assert ta._tool_version("") == 1


def test_tool_version_resolves_real_memory_search_via_production_registry():
    """不 monkeypatch——用真实的 packs.assembly 装配走一遍，证明
    "memory_search" 确实能通过 legacy_name_map 翻译到
    "platform.memory.search" 并在真实注册表里查到（当前版本 1，与
    _LEGACY_TOOL_VERSION 巧合相同，但走的是真查询而不是硬编码回落）。"""
    from thor.intelligence import trajectory_archive as ta

    ta._unified_registry_cache = None  # 强制这个进程内第一次真实装配
    assert ta._tool_version("memory_search") == 1


# ============================================================================
# 6. trajectory_archive.py：retrieval.result / model.call 进 step 白名单
#    （model.delta 依旧排除）
# ============================================================================

def test_build_steps_retrieval_and_model_call_become_steps():
    from datetime import datetime

    from thor.intelligence.trajectory_archive import build_steps

    run = Run(id="run-step-1", tenant_id="t-step", session_id="sess",
             user_id="u1", status=RunStatus.completed,
             agent_config={"name": "pricing-agent"}, usage={})
    events = []
    seq = 1
    for etype, payload in [
        ("tool.call", {"id": "m1", "name": "memory_search",
                       "args": {"query": "pricing"}}),
        ("tool.result", {"id": "m1", "name": "memory_search",
                         "output": '[{"id": "mem-1"}]'}),
        ("retrieval.result", {"tool_call_id": "m1", "query": "pricing",
                              "count": 1, "memory_ids": ["mem-1"],
                              "scores": [0.8]}),
        ("model.delta", {"agent": "default", "text": "hel"}),
        ("model.call", {"model": "gpt-4o", "provider": "p1",
                        "tokens_in": 50, "tokens_out": 12,
                        "cost_usd": 0.002, "latency_ms": 340}),
        ("run.completed", {"content": "done", "usage": {}}),
    ]:
        events.append(RunEvent(tenant_id="t-step", run_id=run.id, seq=seq,
                               type=etype, payload=payload,
                               created_at=datetime(2026, 8, 17, 0, 0, seq)))
        seq += 1

    steps = build_steps(run, events)

    # model.delta 依旧不进轨迹（约定不变）；tool.call/retrieval.result/
    # model.call/终局各自成一个 step，一共 4 个。
    assert len(steps) == 4
    assert [s["role"] for s in steps] == \
        ["assistant", "retrieval", "model", "final"]

    tool_step = steps[0]
    assert tool_step["tool_call"]["name"] == "memory_search"
    assert tool_step["tool_call"]["version"] == 1  # 真实注册表查到的版本

    retrieval_step = steps[1]
    assert retrieval_step["retrieval"]["memory_ids"] == ["mem-1"]
    assert retrieval_step["retrieval"]["count"] == 1
    assert retrieval_step["retrieval"]["scores"] == [0.8]
    assert retrieval_step["tool_call"] is None, "不应该被误当成 tool_call step"

    model_step = steps[2]
    assert model_step["model_call"]["tokens_in"] == 50
    assert model_step["model_call"]["tokens_out"] == 12
    assert model_step["model_call"]["cost_usd"] == 0.002
    assert model_step["model_call"]["latency_ms"] == 340
    assert model_step["model_call"]["model"] == "gpt-4o"
