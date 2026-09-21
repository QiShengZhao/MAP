"""Workflow 编排测试：图校验/模板/表达式单测 + 引擎端到端 + API 测试。

引擎侧通过 wf_env fixture 隔离外部依赖（模型路由/Billing/Redis/DB），
验证：串行上下文传递、condition 分支 + 并行、tool 节点、失败重试、
Skill 业务 SOP 注入、失败跳过后继节点。
"""
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor.runtime.tools import ToolDef, ToolRegistry
from thor.domain.models import (AgentDef, ExecutionDispatchOutbox,
                               ExecutionInvocation, Skill, TenantMember, User,
                               WorkflowDef, WorkflowNodeRun, WorkflowRun)
from thor.execution.workflow import (WorkflowEngine, WorkflowGraph,
                                    WorkflowValidationError, eval_expression,
                                    render_template)
from thor.llm_runtime.model_provider import ModelResult
from thor.scheduling.queue import RunQueue

TENANT = "wf-tenant-1"


# ---------- 数据准备 ----------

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


async def make_workflow(factory, name, nodes, edges, enabled=True,
                       on_complete=None):
    return await _add(factory, WorkflowDef(
        tenant_id=TENANT, name=name, nodes=nodes, edges=edges,
        enabled=enabled, on_complete=on_complete or []))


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
            provider="test", cost_usd=0.0)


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
    monkeypatch.setattr(wf_mod, "redis_client", redis)  # 引擎内直接绑定值
    monkeypatch.setattr(approval_mod, "redis_client", redis)  # 审批服务绑定值
    monkeypatch.setattr(ModelRouter, "get", lambda: router)
    async def _no_token(db, tid):
        return ""
    async def _quota_ok(db, tid):
        return True
    monkeypatch.setattr(BillingService, "get_tenant_newapi_token",
                        _no_token)
    monkeypatch.setattr(BillingService, "check_monthly_quota", _quota_ok)
    async def _no_mcp(db, tid):
        return {}
    monkeypatch.setattr(wf_mod, "load_mcp_tools", _no_mcp)
    async def _no_enqueue(*a, **kw):
        return True
    monkeypatch.setattr(RunQueue, "enqueue", _no_enqueue)
    return SimpleNamespace(factory=factory, router=router, redis=redis)


async def run_workflow(env, wf, payload=None):
    """start + execute 全流程，返回 (outcome, run, {node_id: row})。"""
    async with env.factory() as db:
        run = await WorkflowEngine.start(
            db, tenant_id=TENANT, workflow=wf, payload=payload or {})
    outcome = await WorkflowEngine(TENANT, run.id).execute()
    async with env.factory() as db:
        run2 = await db.get(WorkflowRun, run.id)
        rows = (await db.execute(select(WorkflowNodeRun).where(
            WorkflowNodeRun.run_id == run.id))).scalars().all()
    return outcome, run2, {r.node_id: r for r in rows}


async def test_manual_workflow_start_persists_root_invocation(wf_env):
    workflow = await make_workflow(
        wf_env.factory, "invocation-root", nodes=[], edges=[])

    async with wf_env.factory() as db:
        run = await WorkflowEngine.start(
            db, tenant_id=TENANT, workflow=workflow,
            trigger="manual", payload={})
        invocation = await db.get(ExecutionInvocation, run.invocation_id)

    assert invocation is not None
    assert invocation.execution_kind == "workflow_run"
    assert invocation.execution_id == run.id
    assert invocation.target_kind == "workflow"
    assert invocation.target_id == workflow.id
    assert invocation.root_invocation_id == invocation.id
    assert invocation.parent_invocation_id is None
    assert invocation.definition_digest


async def test_workflow_start_keeps_committed_dispatch_intent_on_queue_failure(
        wf_env, monkeypatch):
    workflow = await make_workflow(
        wf_env.factory, "dispatch-outbox", nodes=[], edges=[])

    async def _queue_unavailable(*args, **kwargs):
        raise ConnectionError("redis unavailable")

    monkeypatch.setattr("thor.scheduling.queue.RunQueue.enqueue",
                        _queue_unavailable)

    async with wf_env.factory() as db:
        run = await WorkflowEngine.start(
            db, tenant_id=TENANT, workflow=workflow,
            trigger="manual", payload={})

    async with wf_env.factory() as db:
        persisted = await db.get(WorkflowRun, run.id)
        outbox = await db.scalar(select(ExecutionDispatchOutbox).where(
            ExecutionDispatchOutbox.execution_id == run.id))

    assert persisted.status == "queued"
    assert outbox is not None
    assert outbox.tenant_id == TENANT
    assert outbox.invocation_id == persisted.invocation_id
    assert outbox.execution_kind == "workflow_run"
    assert outbox.status == "pending"
    assert outbox.attempts == 1
    assert outbox.last_error.startswith("queue_unavailable:")


async def test_start_rejects_partial_parent_invocation_contract(wf_env):
    workflow = await make_workflow(
        wf_env.factory, "invocation-partial-parent", nodes=[], edges=[])

    async with wf_env.factory() as db:
        with pytest.raises(WorkflowValidationError, match="parent invocation"):
            await WorkflowEngine.start(
                db, tenant_id=TENANT, workflow=workflow,
                parent_invocation_id="missing-parent")
        rows = (await db.execute(select(WorkflowRun))).scalars().all()

    assert rows == []


# ---------- 纯函数：模板 / 表达式 / 图 ----------

def test_render_template():
    ctx = {"trigger": {"order": {"id": "o-1"}},
           "n1": {"status": "completed",
                  "output": {"text": "hello", "tags": ["x", "y"]}}}
    assert render_template("{{trigger.order.id}}/{{n1.output.text}}",
                           ctx) == "o-1/hello"
    assert render_template("{{n1.output.tags.1}}", ctx) == "y"
    assert render_template("{{n1.output}}", ctx) == \
        '{"text": "hello", "tags": ["x", "y"]}'
    assert "[missing:n2.output.x]" in render_template("{{n2.output.x}}", ctx)
    assert render_template("", ctx) == ""


def test_eval_expression():
    ctx = {"a": {"status": "completed", "output": {"amount": 120}},
           "trigger": {"sku": "sku-9"}}
    assert eval_expression("{{a.output.amount}} > 100", ctx) is True
    assert eval_expression(
        "{{a.output.amount}} >= 120 and "
        "{{trigger.sku}} in ['sku-1', 'sku-9']", ctx) is True
    assert eval_expression("not ({{a.output.amount}} == 1)", ctx) is True
    with pytest.raises(WorkflowValidationError):
        eval_expression("__import__('os').system('id')", ctx)
    with pytest.raises(WorkflowValidationError):
        eval_expression("lambda x: x", ctx)


def test_graph_ready_nodes_layers():
    nodes = [{"id": "a", "type": "agent"}, {"id": "b", "type": "agent"},
             {"id": "c", "type": "agent"}]
    edges = [{"from": "a", "to": "b"}, {"from": "a", "to": "c"}]
    g = WorkflowGraph(nodes, edges)
    assert set(g.ready_nodes({})) == {"a"}
    assert set(g.ready_nodes(
        {"a": {"status": "completed", "output": {}}})) == {"b", "c"}
    done = {n: {"status": "completed", "output": {}}
            for n in ("a", "b", "c")}
    assert g.ready_nodes(done) == []


def test_graph_validate_cycle_and_self_loop():
    nodes = [{"id": "a", "type": "agent"}, {"id": "b", "type": "agent"}]
    g = WorkflowGraph(nodes, [{"from": "a", "to": "b"},
                              {"from": "b", "to": "a"}])
    with pytest.raises(WorkflowValidationError):
        g.validate(agents={"a"}, tools=set())
    g2 = WorkflowGraph(nodes, [{"from": "a", "to": "a"}])
    with pytest.raises(WorkflowValidationError):
        g2.validate(agents={"a"}, tools=set())


def test_graph_validate_references():
    g = WorkflowGraph([{"id": "a", "type": "agent",
                        "agent_name": "ghost"}], [])
    with pytest.raises(WorkflowValidationError):
        g.validate(agents={"real"}, tools=set())
    g2 = WorkflowGraph([{"id": "t", "type": "tool",
                         "tool_name": "no_such_tool"}], [])
    with pytest.raises(WorkflowValidationError):
        g2.validate(agents=set(), tools={"web_fetch"})
    g3 = WorkflowGraph([{"id": "c", "type": "condition"}], [])
    with pytest.raises(WorkflowValidationError):
        g3.validate()


def test_graph_condition_when_gating():
    nodes = [{"id": "c", "type": "condition"},
             {"id": "t", "type": "agent"}, {"id": "f", "type": "agent"}]
    edges = [{"from": "c", "to": "t", "when": "true"},
             {"from": "c", "to": "f", "when": "false"}]
    g = WorkflowGraph(nodes, edges)
    ctx = {"c": {"status": "completed", "output": {"result": False}}}
    assert g.ready_nodes(ctx) == ["f"]
    # condition 下游边缺少 when → 校验失败
    g2 = WorkflowGraph(nodes, [{"from": "c", "to": "t"}])
    with pytest.raises(WorkflowValidationError):
        g2.validate(agents={"x"}, tools=set())


# ---------- 引擎端到端 ----------

async def test_engine_serial_chain_context(wf_env):
    env = wf_env
    await make_agent(env.factory, "extract", "你是订单提取助手")
    await make_agent(env.factory, "summarize", "你是汇总助手")
    wf = await make_workflow(env.factory, "chain", nodes=[
        {"id": "n1", "name": "提取", "type": "agent",
         "agent_name": "extract", "prompt": "提取订单号", "max_turns": 1},
        {"id": "n2", "name": "汇总", "type": "agent",
         "agent_name": "summarize", "prompt": "汇总: {{n1.output.text}}",
         "max_turns": 1},
    ], edges=[{"from": "n1", "to": "n2"}])
    env.router.responses = [{"content": "ORD-123"}, {"content": "完成"}]

    outcome, run, nodes = await run_workflow(env, wf)

    assert outcome == "completed"
    assert run.status == "completed"
    assert nodes["n1"].status == "completed"
    assert nodes["n1"].output == {"text": "ORD-123"}
    assert nodes["n2"].output == {"text": "完成"}
    # 上下文传递：第二节点 prompt 已渲染第一节点输出
    assert env.router.calls[1][1][-1]["content"] == "汇总: ORD-123"
    # 未配置 Skill 时不注入
    assert "## Skill:" not in env.router.calls[0][1][0]["content"]


async def test_engine_agent_json_output_parsed(wf_env):
    """agent 节点返回 JSON 字符串时输出解析为 dict，
    条件表达式可直接取 {{node.output.field}}。"""
    env = wf_env
    await make_agent(env.factory, "analyst", "补货分析助手")
    wf = await make_workflow(env.factory, "json-out", nodes=[
        {"id": "n1", "name": "分析", "type": "agent",
         "agent_name": "analyst", "prompt": "输出 JSON", "max_turns": 1},
        {"id": "n2", "name": "判断", "type": "condition",
         "expression": "{{n1.output.urgent_count}} > 0"},
        {"id": "n3", "name": "确认", "type": "agent",
         "agent_name": "analyst", "prompt": "确认: {{n1.output.summary}}",
         "max_turns": 1},
    ], edges=[{"from": "n1", "to": "n2"},
              {"from": "n2", "to": "n3", "when": "true"}])
    env.router.responses = [
        {"content": '{"urgent_count": 2, "need_replenish": true, '
                     '"summary": "库存不足"}'},
        {"content": "ok"}]

    outcome, run, nodes = await run_workflow(env, wf)

    assert outcome == "completed"
    assert nodes["n1"].output == {"urgent_count": 2,
                                  "need_replenish": True,
                                  "summary": "库存不足"}
    assert nodes["n2"].output == {"result": True}
    assert nodes["n3"].status == "completed"
    # 模板引用已解析后的 dict 字段
    assert env.router.calls[1][1][-1]["content"] == "确认: 库存不足"


async def test_engine_condition_branch_and_parallel(wf_env):
    env = wf_env
    await make_agent(env.factory, "branch_a", "A 助手")
    await make_agent(env.factory, "branch_b", "B 助手")
    wf = await make_workflow(env.factory, "branch", nodes=[
        {"id": "c", "name": "判断", "type": "condition",
         "expression": "{{trigger.amount}} > 100"},
        {"id": "a", "name": "大单", "type": "agent", "agent_name": "branch_a",
         "prompt": "处理大单", "max_turns": 1},
        {"id": "b", "name": "小单", "type": "agent", "agent_name": "branch_b",
         "prompt": "处理小单", "max_turns": 1},
    ], edges=[{"from": "c", "to": "a", "when": "true"},
              {"from": "c", "to": "b", "when": "false"}])
    env.router.responses = [{"content": "a-done"}, {"content": "b-done"}]

    outcome, run, nodes = await run_workflow(env, wf,
                                             payload={"amount": 500})

    assert outcome == "completed"
    assert nodes["c"].output == {"result": True}
    assert nodes["a"].status == "completed"
    assert nodes["b"].status == "skipped"
    assert len(env.router.calls) == 1  # 只走 true 分支
    assert env.router.calls[0][1][-1]["content"] == "处理大单"


async def test_engine_tool_node_with_template_args(wf_env):
    env = wf_env

    async def _sum(ctx, a, b):
        return {"sum": a + b}

    _register_tool("wf_test_sum", _sum)
    try:
        wf = await make_workflow(env.factory, "tool", nodes=[
            {"id": "t", "name": "求和", "type": "tool",
             "tool_name": "wf_test_sum",
             "args": {"a": "{{trigger.a}}", "b": 2}},
        ], edges=[])
        outcome, run, nodes = await run_workflow(env, wf, payload={"a": 1})
        assert outcome == "completed"
        assert nodes["t"].status == "completed"
        assert nodes["t"].output == {"sum": 3}
    finally:
        _unregister_tool("wf_test_sum")


async def test_engine_tool_retry_then_success(wf_env):
    env = wf_env
    calls = {"n": 0}

    async def _flaky(ctx):
        calls["n"] += 1
        if calls["n"] == 1:
            return {"error": "boom"}
        return "ok"

    _register_tool("wf_test_flaky", _flaky)
    try:
        wf = await make_workflow(env.factory, "retry", nodes=[
            {"id": "t", "name": "重试", "type": "tool",
             "tool_name": "wf_test_flaky", "retry": 1},
        ], edges=[])
        outcome, run, nodes = await run_workflow(env, wf)
        assert outcome == "completed"
        assert nodes["t"].status == "completed"
        assert nodes["t"].attempts == 1
        assert nodes["t"].output == {"text": "ok"}
        assert calls["n"] == 2  # 首次失败 + 重试成功
    finally:
        _unregister_tool("wf_test_flaky")


async def test_engine_skill_sop_injected(wf_env):
    env = wf_env
    await make_skill(env.factory, "erp_sop", "必须先校验库存再发货")
    await make_agent(env.factory, "erp_agent", "你是 ERP 助手")
    wf = await make_workflow(env.factory, "sop", nodes=[
        {"id": "a", "name": "ERP 处理", "type": "agent",
         "agent_name": "erp_agent", "skills": ["erp_sop"],
         "prompt": "处理订单", "max_turns": 1},
    ], edges=[])
    env.router.responses = [{"content": "done"}]

    outcome, run, nodes = await run_workflow(env, wf)

    assert outcome == "completed"
    system = env.router.calls[0][1][0]["content"]
    assert "## Skill: erp_sop" in system
    assert "必须先校验库存再发货" in system


async def test_engine_failure_skips_downstream(wf_env):
    env = wf_env
    await make_agent(env.factory, "after", "后继助手")

    async def _bad(ctx):
        return {"error": "boom"}

    _register_tool("wf_test_bad", _bad)
    try:
        wf = await make_workflow(env.factory, "fail", nodes=[
            {"id": "t", "name": "故障", "type": "tool",
             "tool_name": "wf_test_bad"},
            {"id": "a", "name": "后继", "type": "agent",
             "agent_name": "after", "prompt": "收尾", "max_turns": 1},
        ], edges=[{"from": "t", "to": "a"}])
        outcome, run, nodes = await run_workflow(env, wf)
        assert outcome == "failed"
        assert run.status == "failed"
        assert nodes["t"].status == "failed"
        assert nodes["a"].status == "skipped"
        assert env.router.calls == []  # 后继 agent 未执行
    finally:
        _unregister_tool("wf_test_bad")


# ---------- API ----------

async def _admin_auth(client, db_session, email):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register",
                      json={**cred, "tenant_name": "wf-api"})
    user = await db_session.scalar(select(User).where(User.email == email))
    user.is_platform_admin = True
    await db_session.commit()
    tok = (await client.post("/v1/auth/login",
                             json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {tok}"}


async def test_api_workflow_crud_and_validate(client, db_session):
    h = await _admin_auth(client, db_session, "wf@x.com")
    user = await db_session.scalar(select(User).where(User.email == "wf@x.com"))
    member = await db_session.scalar(select(TenantMember).where(
        TenantMember.user_id == user.id))
    # create 现在会校验节点引用的 Agent 存在性，预置被测 Agent
    db_session.add(AgentDef(
        tenant_id=member.tenant_id, name="analyst",
        instructions="分析师", model="gpt-4o-mini", tools=[], enabled=True))
    await db_session.commit()
    r = await client.post("/v1/workflows", headers=h, json={
        "name": "erp-ops", "description": "ERP 业务编排",
        "nodes": [{"id": "n1", "name": "订单分析", "type": "agent",
                   "agent_name": "analyst", "prompt": "分析订单",
                   "skills": ["erp_sop"], "max_turns": 5}],
        "edges": []})
    assert r.status_code == 201
    wid = r.json()["id"]

    lst = (await client.get("/v1/workflows", headers=h)).json()
    assert len(lst) == 1 and lst[0]["name"] == "erp-ops"

    got = (await client.get(f"/v1/workflows/{wid}", headers=h)).json()
    assert got["nodes"][0]["skills"] == ["erp_sop"]

    upd = await client.put(f"/v1/workflows/{wid}", headers=h, json={
        "name": "erp-ops-v2", "nodes": [{"id": "n1", "type": "condition",
                                              "expression": "1 > 0"}],
        "edges": []})
    assert upd.status_code == 200

    # 自环坏图 → 422
    bad = await client.post(f"/v1/workflows/{wid}/validate", headers=h,
                            json={"name": "bad", "nodes": [
                                {"id": "c", "type": "condition",
                                 "expression": "1 > 0"}],
                                "edges": [{"from": "c", "to": "c"}]})
    assert bad.status_code == 422

    ok = await client.post(f"/v1/workflows/{wid}/validate", headers=h,
                           json={"name": "ok", "nodes": [
                               {"id": "c", "type": "condition",
                                "expression": "1 > 0"}],
                               "edges": []})
    assert ok.status_code == 200

    dl = await client.delete(f"/v1/workflows/{wid}", headers=h)
    assert dl.status_code == 200


async def test_api_workflow_complex_roundtrip(client, db_session):
    """复杂编排（loop/join/approval/on_error）经 API 完整往返 + 校验。"""
    _register_tool("wf_echo", lambda args: "ok")
    try:
        h = await _admin_auth(client, db_session, "wfc@x.com")
        nodes = [
            {"id": "lp", "name": "遍历订单", "type": "loop",
             "items": "{{trigger.orders}}", "max_iter": 20},
            {"id": "b1", "name": "处理订单", "type": "tool",
             "tool_name": "wf_echo", "args": {"item": "{{lp.output.item}}"}},
            {"id": "jn", "name": "汇总", "type": "join", "source": "lp"},
            {"id": "ap", "name": "人工审批", "type": "approval",
             "title": "请审批 {{trigger.order_id}}",
             "description": "共 {{jn.output.count}} 条",
             "approvers": ["u1"]},
            {"id": "fx", "name": "降级处理", "type": "tool",
             "tool_name": "wf_echo", "args": {"msg": "degraded"}},
        ]
        edges = [
            {"from": "lp", "to": "b1"},
            {"from": "b1", "to": "jn"},
            {"from": "jn", "to": "ap"},
            {"from": "jn", "to": "fx", "on_error": True},
        ]
        r = await client.post("/v1/workflows", headers=h, json={
            "name": "complex-ops", "nodes": nodes, "edges": edges})
        assert r.status_code == 201
        wid = r.json()["id"]

        got = (await client.get(f"/v1/workflows/{wid}", headers=h)).json()
        by_id = {n["id"]: n for n in got["nodes"]}
        assert by_id["lp"]["items"] == "{{trigger.orders}}"
        assert by_id["lp"]["max_iter"] == 20
        assert by_id["jn"]["source"] == "lp"
        assert by_id["ap"]["approvers"] == ["u1"]
        assert by_id["ap"]["title"].startswith("请审批")
        assert got["edges"][3]["on_error"] is True

        ok = await client.post(f"/v1/workflows/{wid}/validate", headers=h,
                               json={"name": "complex-ops",
                                     "nodes": nodes, "edges": edges})
        assert ok.status_code == 200

        # join.source 指向非 loop → 422
        bad = await client.post(f"/v1/workflows/{wid}/validate", headers=h,
                                json={"name": "bad", "nodes": [
                                    {"id": "x", "type": "tool",
                                     "tool_name": "wf_echo"},
                                    {"id": "jn", "type": "join",
                                     "source": "x"}],
                                    "edges": [{"from": "x", "to": "jn"}]})
        assert bad.status_code == 422
    finally:
        _unregister_tool("wf_echo")


async def test_api_workflow_trigger_and_runs(client, db_session, monkeypatch,
                                             redis):
    from thor.api import routes_workflow as rwf_mod
    monkeypatch.setattr(rwf_mod, "redis_client", redis)

    async def _no_enqueue(*a, **kw):
        return True
    monkeypatch.setattr("thor.scheduling.queue.RunQueue.enqueue",
                        _no_enqueue)
    h = await _admin_auth(client, db_session, "wfr@x.com")
    wid = (await client.post("/v1/workflows", headers=h, json={
        "name": "trigger-me",
        "nodes": [{"id": "n1", "type": "condition", "expression": "1 > 0"}],
        "edges": []})).json()["id"]

    r = await client.post(f"/v1/workflows/{wid}/runs", headers=h,
                          json={"payload": {"order_id": "o-9"}})
    assert r.status_code == 202
    run_id = r.json()["run_id"]

    runs = (await client.get("/v1/workflow-runs", headers=h)).json()
    assert len(runs) == 1
    assert runs[0]["id"] == run_id
    assert runs[0]["status"] == "queued"
    assert runs[0]["workflow_name"] == "trigger-me"

    detail = (await client.get(f"/v1/workflow-runs/{run_id}",
                               headers=h)).json()
    assert detail["trigger_payload"] == {"order_id": "o-9"}
    assert len(detail["nodes"]) == 1
    assert detail["nodes"][0]["node_id"] == "n1"

    ok = await client.post(f"/v1/workflow-runs/{run_id}/cancel", headers=h)
    assert ok.status_code == 200

    # 未启用编排不可触发
    await client.put(f"/v1/workflows/{wid}", headers=h, json={
        "name": "trigger-me", "enabled": False,
        "nodes": [{"id": "n1", "type": "condition", "expression": "1 > 0"}],
        "edges": []})
    r2 = await client.post(f"/v1/workflows/{wid}/runs", headers=h,
                           json={"payload": {}})
    assert r2.status_code == 422


async def test_api_workflow_manual_resume_marks_queue_delivery_explicitly(
        client, db_session, monkeypatch, redis):
    from thor.api import routes_workflow as rwf_mod

    monkeypatch.setattr(rwf_mod, "redis_client", redis)
    enqueued = []

    async def _capture_enqueue(*args, **kwargs):
        enqueued.append((args, kwargs))
        return True

    monkeypatch.setattr(
        "thor.scheduling.queue.RunQueue.enqueue", _capture_enqueue)
    headers = await _admin_auth(client, db_session, "wf-resume@x.com")
    workflow_id = (await client.post("/v1/workflows", headers=headers, json={
        "name": "manual-resume-api",
        "nodes": [{"id": "n1", "type": "condition",
                   "expression": "1 > 0"}],
        "edges": [],
    })).json()["id"]
    run_id = (await client.post(
        f"/v1/workflows/{workflow_id}/runs", headers=headers,
        json={"payload": {}})).json()["run_id"]

    run = await db_session.get(WorkflowRun, run_id)
    run.status = "failed"
    await db_session.commit()

    response = await client.post(
        f"/v1/workflow-runs/{run_id}/resume", headers=headers)

    assert response.status_code == 200
    assert enqueued[-1][0][1] == run_id
    assert enqueued[-1][1] == {
        "kind": "workflow", "resume": True, "manual_resume": True,
    }


async def test_api_workflow_member_cannot_trigger_or_cancel(client, db_session,
                                                            monkeypatch, redis):
    from thor.api import routes_workflow as rwf_mod
    monkeypatch.setattr(rwf_mod, "redis_client", redis)

    async def _no_enqueue(*a, **kw):
        return True
    monkeypatch.setattr("thor.scheduling.queue.RunQueue.enqueue", _no_enqueue)
    admin_headers = await _admin_auth(client, db_session, "wf-member@x.com")
    wid = (await client.post("/v1/workflows", headers=admin_headers, json={
        "name": "admin-only-run",
        "nodes": [{"id": "n1", "type": "condition", "expression": "1 > 0"}],
        "edges": []})).json()["id"]
    run_id = (await client.post(f"/v1/workflows/{wid}/runs", headers=admin_headers,
                                json={"payload": {}})).json()["run_id"]

    admin_user = await db_session.scalar(select(User).where(
        User.email == "wf-member@x.com"))
    member = await db_session.scalar(select(TenantMember).where(
        TenantMember.user_id == admin_user.id))
    member.role = "member"
    await db_session.commit()
    credentials = {"email": "wf-member@x.com", "password": "Str0ng!Passw0rd"}
    token = (await client.post("/v1/auth/login", json=credentials)).json()["access_token"]
    member_headers = {"Authorization": f"Bearer {token}"}

    trigger = await client.post(f"/v1/workflows/{wid}/runs", headers=member_headers,
                                json={"payload": {"order_id": "o-1"}})
    assert trigger.status_code == 403
    cancel = await client.post(f"/v1/workflow-runs/{run_id}/cancel",
                               headers=member_headers)
    assert cancel.status_code == 403


async def test_api_mcp_servers_crud(client, db_session):
    h = await _admin_auth(client, db_session, "mcp@x.com")
    r = await client.post("/v1/mcp-servers", headers=h, json={
        "name": "erp-mcp", "url": "http://mcp.example.com/mcp",
        "headers": {"Authorization": "Bearer t"}, "timeout_seconds": 15})
    assert r.status_code == 201
    sid = r.json()["id"]

    lst = (await client.get("/v1/mcp-servers", headers=h)).json()
    assert len(lst) == 1 and lst[0]["name"] == "erp-mcp"

    upd = await client.put(f"/v1/mcp-servers/{sid}", headers=h, json={
        "name": "erp-mcp", "url": "http://127.0.0.1:1/mcp"})
    assert upd.status_code == 200

    # 连通性测试：不可达地址 → 422（McpError）
    t = await client.post(f"/v1/mcp-servers/{sid}/test", headers=h)
    assert t.status_code == 422

    dl = await client.delete(f"/v1/mcp-servers/{sid}", headers=h)
    assert dl.status_code == 200


# ---------- 复杂编排：loop / join / approval / on_error ----------

def test_graph_validate_loop_join_rules():
    # loop 缺 items
    with pytest.raises(WorkflowValidationError):
        WorkflowGraph([{"id": "lp", "type": "loop"}], []).validate()
    # join 的 source 必须是 loop
    with pytest.raises(WorkflowValidationError):
        WorkflowGraph(
            [{"id": "a", "type": "tool", "tool_name": "x"},
             {"id": "jn", "type": "join", "source": "a"}],
            []).validate()
    # 循环体为空
    with pytest.raises(WorkflowValidationError):
        WorkflowGraph(
            [{"id": "lp", "type": "loop", "items": "{{trigger.l}}"},
             {"id": "jn", "type": "join", "source": "lp"}],
            [{"from": "lp", "to": "jn"}]).validate()
    # 嵌套循环：内层 loop/join 允许出现在外层循环体中
    g_nest = WorkflowGraph(
        [{"id": "lp", "type": "loop", "items": "{{trigger.l}}"},
         {"id": "in", "type": "loop", "items": "{{trigger.l}}"},
         {"id": "b", "type": "tool", "tool_name": "x"},
         {"id": "j2", "type": "join", "source": "in"},
         {"id": "jn", "type": "join", "source": "lp"}],
        [{"from": "lp", "to": "in"}, {"from": "in", "to": "b"},
         {"from": "b", "to": "j2"}, {"from": "j2", "to": "jn"}])
    g_nest.validate(agents=set(), tools={"x"})
    # 外层 body 排除内层循环体节点 b，保留内层 loop/join 本身
    assert g_nest.loop_bodies()["lp"] == ["in", "j2"]
    assert g_nest.loop_bodies()["in"] == ["b"]
    # 节点同时属于两个平级循环体（非嵌套）-> 报错
    with pytest.raises(WorkflowValidationError):
        WorkflowGraph(
            [{"id": "lp1", "type": "loop", "items": "{{trigger.l}}"},
             {"id": "lp2", "type": "loop", "items": "{{trigger.l}}"},
             {"id": "b", "type": "tool", "tool_name": "x"},
             {"id": "j1", "type": "join", "source": "lp1"},
             {"id": "j2", "type": "join", "source": "lp2"}],
            [{"from": "lp1", "to": "b"}, {"from": "b", "to": "j1"},
             {"from": "lp2", "to": "b"}, {"from": "b", "to": "j2"}]) \
            .validate(agents=set(), tools={"x"})
    # loop mode / timeout 校验
    with pytest.raises(WorkflowValidationError):
        WorkflowGraph(
            [{"id": "lp", "type": "loop", "items": "{{trigger.l}}",
              "mode": "random"}], []).validate()
    # join aggregate 校验
    with pytest.raises(WorkflowValidationError):
        WorkflowGraph(
            [{"id": "lp", "type": "loop", "items": "{{trigger.l}}"},
             {"id": "jn", "type": "join", "source": "lp",
              "aggregate": "weird"}],
            [{"from": "lp", "to": "jn"}]).validate()
    # on_error 不能带 when；循环体内禁 on_error
    with pytest.raises(WorkflowValidationError):
        WorkflowGraph(
            [{"id": "a", "type": "condition", "expression": "1 > 0"},
             {"id": "b", "type": "tool", "tool_name": "x"}],
            [{"from": "a", "to": "b", "on_error": True, "when": "true"}]
        ).validate(agents=set(), tools={"x"})
    # 合法结构
    g = WorkflowGraph(
        [{"id": "lp", "type": "loop", "items": "{{trigger.l}}"},
         {"id": "b1", "type": "tool", "tool_name": "x"},
         {"id": "jn", "type": "join", "source": "lp"}],
        [{"from": "lp", "to": "b1"}, {"from": "b1", "to": "jn"}])
    g.validate(agents=set(), tools={"x"})
    assert g.loop_bodies() == {"lp": ["b1"]}


async def test_engine_loop_join(wf_env):
    env = wf_env
    seen = []

    async def _echo(ctx, item, suffix):
        seen.append(item)
        return {"echo": f"{item}{suffix}"}

    _register_tool("wf_echo", _echo)
    try:
        wf = await make_workflow(env.factory, "loop-join", nodes=[
            {"id": "lp", "name": "遍历", "type": "loop",
             "items": "{{trigger.skus}}", "max_iter": 5},
            {"id": "b1", "name": "逐项处理", "type": "tool",
             "tool_name": "wf_echo",
             "args": {"item": "{{lp.output.item}}", "suffix": "-ok"}},
            {"id": "jn", "name": "汇总", "type": "join", "source": "lp"},
        ], edges=[{"from": "lp", "to": "b1"}, {"from": "b1", "to": "jn"}])
        env.router.responses = []

        outcome, run, nodes = await run_workflow(
            env, wf, payload={"skus": ["s1", "s2", "s3"]})

        assert outcome == "completed"
        assert seen == ["s1", "s2", "s3"]  # 迭代串行且按序
        insts = sorted([k for k in nodes if k.startswith("b1@")],
                       key=lambda k: int(k.split(":")[1]))
        assert len(insts) == 3
        assert [nodes[k].output for k in insts] == [
            {"echo": "s1-ok"}, {"echo": "s2-ok"}, {"echo": "s3-ok"}]
        assert nodes["lp"].output["count"] == 3
        assert nodes["jn"].output["count"] == 3
        assert nodes["jn"].output["results"] == [
            {"echo": "s1-ok"}, {"echo": "s2-ok"}, {"echo": "s3-ok"}]
    finally:
        _unregister_tool("wf_echo")


async def test_engine_loop_condition_inside(wf_env):
    """循环体内 condition：每轮按 item 走不同分支。"""
    env = wf_env
    picked = []

    async def _pick(ctx, tag):
        picked.append(tag)
        return {"picked": tag}

    _register_tool("wf_pick", _pick)
    try:
        wf = await make_workflow(env.factory, "loop-cond", nodes=[
            {"id": "lp", "name": "遍历", "type": "loop",
             "items": "{{trigger.products}}"},
            {"id": "cd", "name": "单价判断", "type": "condition",
             "expression": "{{lp.output.item.price}} > 10"},
            {"id": "hi", "name": "高价", "type": "tool",
             "tool_name": "wf_pick", "args": {"tag": "hi"}},
            {"id": "lo", "name": "低价", "type": "tool",
             "tool_name": "wf_pick", "args": {"tag": "lo"}},
            {"id": "jn", "name": "汇总", "type": "join", "source": "lp"},
        ], edges=[{"from": "lp", "to": "cd"},
                  {"from": "cd", "to": "hi", "when": "true"},
                  {"from": "cd", "to": "lo", "when": "false"},
                  {"from": "hi", "to": "jn"}, {"from": "lo", "to": "jn"}])
        env.router.responses = []

        outcome, run, nodes = await run_workflow(
            env, wf,
            payload={"products": [{"sku": "a", "price": 5},
                                  {"sku": "b", "price": 20}]})

        assert outcome == "completed"
        assert picked == ["lo", "hi"]  # 第1轮低价、第2轮高价
        # 每轮分支互斥
        assert nodes["cd@lp:0"].output == {"result": False}
        assert nodes["cd@lp:1"].output == {"result": True}
        assert nodes["hi@lp:0"].status == "skipped"
        assert nodes["lo@lp:0"].status == "completed"
        assert nodes["hi@lp:1"].status == "completed"
        assert nodes["lo@lp:1"].status == "skipped"
        assert nodes["jn"].output["count"] == 2
    finally:
        _unregister_tool("wf_pick")


async def test_engine_join_multi_branch(wf_env):
    """普通 join：并行分支聚合。"""
    env = wf_env

    async def _val(ctx, v):
        return {"v": v}

    _register_tool("wf_val", _val)
    try:
        wf = await make_workflow(env.factory, "join-multi", nodes=[
            {"id": "a", "name": "A", "type": "tool",
             "tool_name": "wf_val", "args": {"v": 1}},
            {"id": "b", "name": "B", "type": "tool",
             "tool_name": "wf_val", "args": {"v": 2}},
            {"id": "jn", "name": "汇总", "type": "join"},
        ], edges=[{"from": "a", "to": "jn"}, {"from": "b", "to": "jn"}])
        env.router.responses = []

        outcome, run, nodes = await run_workflow(env, wf)

        assert outcome == "completed"
        assert nodes["jn"].output["count"] == 2
        assert nodes["jn"].output["results"] == [{"v": 1}, {"v": 2}]
    finally:
        _unregister_tool("wf_val")


async def test_engine_approval_approved(wf_env):
    import asyncio as _asyncio
    env = wf_env
    await make_agent(env.factory, "fin", "收尾助手")
    wf = await make_workflow(env.factory, "approve-ok", nodes=[
        {"id": "ap", "name": "人工审批", "type": "approval",
         "title": "确认采购 {{trigger.po}}"},
        {"id": "ok", "name": "通过", "type": "agent", "agent_name": "fin",
         "prompt": "继续", "max_turns": 1},
        {"id": "no", "name": "拒绝", "type": "agent", "agent_name": "fin",
         "prompt": "停止", "max_turns": 1},
    ], edges=[{"from": "ap", "to": "ok", "when": "true"},
              {"from": "ap", "to": "no", "when": "false"}])
    env.router.responses = [{"content": "done"}]

    task = _asyncio.create_task(
        run_workflow(env, wf, payload={"po": "PO-1"}))
    run_id = None
    for _ in range(30):
        await _asyncio.sleep(0.2)
        async with env.factory() as db:
            r = (await db.execute(select(WorkflowRun).where(
                WorkflowRun.workflow_id == wf.id))).scalars().first()
            if r and r.status == "awaiting_approval":
                run_id = r.id
                break
    assert run_id, "approval 节点未进入等待状态"

    from thor.llm_runtime.approval import ApprovalService
    await ApprovalService.notify(TENANT, run_id, "ap", True, "tester")
    outcome, run, nodes = await task

    assert outcome == "completed"
    assert nodes["ap"].output["approved"] is True
    assert nodes["ok"].status == "completed"
    assert nodes["no"].status == "skipped"
    assert len(env.router.calls) == 1


async def test_engine_approval_rejected(wf_env):
    import asyncio as _asyncio
    env = wf_env
    await make_agent(env.factory, "fin2", "收尾助手")
    wf = await make_workflow(env.factory, "approve-no", nodes=[
        {"id": "ap", "name": "人工审批", "type": "approval",
         "title": "确认"},
        {"id": "ok", "name": "通过", "type": "agent", "agent_name": "fin2",
         "prompt": "继续", "max_turns": 1},
        {"id": "no", "name": "拒绝", "type": "agent", "agent_name": "fin2",
         "prompt": "停止", "max_turns": 1},
    ], edges=[{"from": "ap", "to": "ok", "when": "true"},
              {"from": "ap", "to": "no", "when": "false"}])
    env.router.responses = [{"content": "stop"}]

    task = _asyncio.create_task(run_workflow(env, wf))
    run_id = None
    for _ in range(30):
        await _asyncio.sleep(0.2)
        async with env.factory() as db:
            r = (await db.execute(select(WorkflowRun).where(
                WorkflowRun.workflow_id == wf.id))).scalars().first()
            if r and r.status == "awaiting_approval":
                run_id = r.id
                break
    assert run_id

    from thor.llm_runtime.approval import ApprovalService
    await ApprovalService.notify(TENANT, run_id, "ap", False, "boss")
    outcome, run, nodes = await task

    assert outcome == "completed"
    assert nodes["ap"].output["approved"] is False
    assert nodes["ok"].status == "skipped"
    assert nodes["no"].status == "completed"


async def test_engine_on_error_recovery(wf_env):
    """节点失败走 on_error 修复分支：修复后续继续，失败节点正常下游跳过。"""
    env = wf_env

    async def _boom(ctx):
        raise RuntimeError("erp down")

    async def _fix(ctx):
        return {"note": "degraded"}

    _register_tool("wf_boom", _boom)
    _register_tool("wf_fix", _fix)
    try:
        wf = await make_workflow(env.factory, "recover", nodes=[
            {"id": "n1", "name": "主流程", "type": "tool",
             "tool_name": "wf_boom"},
            {"id": "r1", "name": "降级修复", "type": "tool",
             "tool_name": "wf_fix"},
            {"id": "n2", "name": "修复后续", "type": "tool",
             "tool_name": "wf_fix"},
            {"id": "n3", "name": "正常下游", "type": "tool",
             "tool_name": "wf_fix"},
        ], edges=[{"from": "n1", "to": "r1", "on_error": True},
                  {"from": "n1", "to": "n3"},
                  {"from": "r1", "to": "n2"}])
        env.router.responses = []

        outcome, run, nodes = await run_workflow(env, wf)

        assert outcome == "completed"
        assert nodes["n1"].status == "failed"
        assert nodes["r1"].status == "completed"
        assert nodes["n2"].status == "completed"
        assert nodes["n3"].status == "skipped"
    finally:
        _unregister_tool("wf_boom")
        _unregister_tool("wf_fix")


async def test_engine_loop_empty_items(wf_env):
    """items 为空列表：循环体不执行，join 输出空聚合，流程正常完成。"""
    env = wf_env
    wf = await make_workflow(env.factory, "loop-empty", nodes=[
        {"id": "lp", "name": "遍历", "type": "loop",
         "items": "{{trigger.skus}}"},
        {"id": "b1", "name": "体", "type": "condition",
         "expression": "1 > 0"},
        {"id": "jn", "name": "汇总", "type": "join", "source": "lp"},
    ], edges=[{"from": "lp", "to": "b1"}, {"from": "b1", "to": "jn"}])
    env.router.responses = []

    outcome, run, nodes = await run_workflow(env, wf, payload={"skus": []})

    assert outcome == "completed"
    assert nodes["lp"].output["count"] == 0
    assert nodes["jn"].output["count"] == 0
    assert not any(k.startswith("b1@") for k in nodes)


# ---------- 深化：嵌套循环 / 并行循环 / 循环超时 / 审批超时 / join 聚合 ----------

async def test_engine_nested_loop_join(wf_env):
    """嵌套循环：外层 2 轮 × 内层 3 轮；内层 join 按外层轮次各自聚合，
    外层 join 聚合内层 join 结果。"""
    env = wf_env

    async def _gen_list(ctx, v):
        return {"list": [f"x-{v}", f"y-{v}", f"z-{v}"]}

    async def _echo(ctx, v):
        return {"echo": v}

    _register_tool("wf_gen", _gen_list)
    _register_tool("wf_echo", _echo)
    try:
        wf = await make_workflow(env.factory, "nested-loop", nodes=[
            {"id": "lp", "name": "外层", "type": "loop",
             "items": "{{trigger.outer}}"},
            {"id": "a", "name": "生成内层列表", "type": "tool",
             "tool_name": "wf_gen", "args": {"v": "{{lp.output.item}}"}},
            {"id": "l2", "name": "内层", "type": "loop",
             "items": "{{a.output.list}}"},
            {"id": "b", "name": "逐项", "type": "tool",
             "tool_name": "wf_echo", "args": {"v": "{{l2.output.item}}"}},
            {"id": "j2", "name": "内层汇总", "type": "join",
             "source": "l2"},
            {"id": "j1", "name": "外层汇总", "type": "join",
             "source": "lp"},
        ], edges=[{"from": "lp", "to": "a"}, {"from": "a", "to": "l2"},
                  {"from": "l2", "to": "b"}, {"from": "b", "to": "j2"},
                  {"from": "j2", "to": "j1"}])
        env.router.responses = []

        outcome, run, nodes = await run_workflow(
            env, wf, payload={"outer": ["A", "B"]})

        assert outcome == "completed"
        # 外层 2 轮实例；内层 2×3 = 6 个 b 实例，iter 记录内层轮次
        assert len([k for k in nodes if k == "a@lp:0" or k == "a@lp:1"]) == 2
        bs = [k for k in nodes if k.startswith("b@lp:")]
        assert len(bs) == 6
        assert sorted({nodes[k].iter for k in bs}) == [1, 2, 3]
        assert "b@lp:0@l2:0" in nodes and "b@lp:1@l2:2" in nodes
        # 内层 join 每轮各自聚合 3 个 b 结果
        assert nodes["j2@lp:0"].output["count"] == 3
        assert nodes["j2@lp:1"].output["count"] == 3
        assert nodes["j2@lp:0"].output["results"][0] == {"echo": "x-A"}
        assert nodes["j2@lp:1"].output["results"][2] == {"echo": "z-B"}
        # 外层 join 聚合内层 join 的两轮输出
        assert nodes["j1"].output["count"] == 2
        assert nodes["j1"].output["results"][0]["count"] == 3
    finally:
        _unregister_tool("wf_gen")
        _unregister_tool("wf_echo")


async def test_engine_loop_parallel_mode(wf_env):
    """并行循环：全部轮次一次性展开，join 等齐后聚合（sum）。"""
    env = wf_env
    seen = []

    async def _num(ctx, v):
        seen.append(v)
        return {"value": int(v)}

    _register_tool("wf_num", _num)
    try:
        wf = await make_workflow(env.factory, "loop-parallel", nodes=[
            {"id": "lp", "type": "loop", "items": "{{trigger.nums}}",
             "mode": "parallel"},
            {"id": "b1", "type": "tool", "tool_name": "wf_num",
             "args": {"v": "{{lp.output.item}}"}},
            {"id": "jn", "type": "join", "source": "lp",
             "aggregate": "sum"},
        ], edges=[{"from": "lp", "to": "b1"}, {"from": "b1", "to": "jn"}])
        env.router.responses = []

        outcome, run, nodes = await run_workflow(
            env, wf, payload={"nums": [1, 2, 3, 4]})

        assert outcome == "completed"
        insts = [k for k in nodes if k.startswith("b1@")]
        assert len(insts) == 4
        assert sorted(nodes[k].iter for k in insts) == [1, 2, 3, 4]
        assert nodes["jn"].output == {"total": 10.0, "count": 4}
        # items 为原始 int 列表，渲染保持类型
        assert sorted(seen) == [1, 2, 3, 4]
    finally:
        _unregister_tool("wf_num")


def test_engine_loop_timeout_interrupt(wf_env):
    """循环超时中断：不再启动新轮，未启动轮次标记 skipped，total 截断。"""
    import time
    from thor.execution import workflow as wf_mod
    engine = wf_mod.WorkflowEngine(TENANT, "run-x")
    engine._loop_bodies = {"lp": ["b1"]}
    st = engine._new_loop_state()
    st.update(total=3, items=[1, 2, 3], rounds=1, mode="serial",
              timeout=1, started_at=time.monotonic() - 10)
    engine._loop_state[("lp", "")] = st
    graph = WorkflowGraph(
        [{"id": "lp", "type": "loop", "items": "{{trigger.l}}"},
         {"id": "b1", "type": "tool", "tool_name": "x"}], [])
    ctx = {"lp": {"status": "completed", "output": {"count": 3}}}
    engine._advance_loops(graph, ctx, {}, db=None)
    assert st["total"] == 1  # 截断为已启动轮数
    assert st["rounds"] == 1
    assert ctx["b1@lp:1"]["status"] == "skipped"
    assert ctx["b1@lp:2"]["status"] == "skipped"


async def test_engine_approval_timeout_reject(wf_env, monkeypatch):
    """审批超时自动拒绝：approved=False/reason=timeout，审批单落库 rejected。"""
    from thor.execution import workflow as wf_mod

    async def _fast_sleep(_s):
        return None

    monkeypatch.setattr(wf_mod.asyncio, "sleep", _fast_sleep)
    env = wf_env
    wf = await make_workflow(env.factory, "ap-timeout", nodes=[
        {"id": "ap", "type": "approval", "title": "审批",
         "timeout_sec": 1},
        {"id": "b1", "type": "condition", "expression": "1 > 0"},
    ], edges=[{"from": "ap", "to": "b1"}])
    env.router.responses = []

    outcome, run, nodes = await run_workflow(env, wf)

    assert outcome == "completed"
    assert nodes["ap"].output["approved"] is False
    assert nodes["ap"].output["reason"] == "timeout"
    assert nodes["b1"].status == "completed"
    from thor.domain.models import ApprovalRequest, ApprovalStatus
    async with env.factory() as db:
        req = (await db.execute(select(ApprovalRequest).where(
            ApprovalRequest.run_id == run.id))).scalars().first()
    assert req is not None and req.status == ApprovalStatus.rejected
    assert req.reason == "timeout"


async def test_engine_join_aggregate(wf_env):
    """join 聚合函数：sum / avg / concat（含自定义分隔符）。"""
    env = wf_env

    async def _num(ctx, v):
        return {"value": int(v)}

    _register_tool("wf_num", _num)
    try:
        cases = [
            ("sum", ",", {"total": 10.0, "count": 4}),
            ("avg", ",", {"avg": 2.5, "count": 4}),
            ("concat", "|", {"text": "1|2|3|4", "count": 4}),
        ]
        for agg, sep, expected in cases:
            wf = await make_workflow(env.factory, f"agg-{agg}", nodes=[
                {"id": "lp", "type": "loop", "items": "{{trigger.nums}}"},
                {"id": "b1", "type": "tool", "tool_name": "wf_num",
                 "args": {"v": "{{lp.output.item}}"}},
                {"id": "jn", "type": "join", "source": "lp",
                 "aggregate": agg, "separator": sep},
            ], edges=[{"from": "lp", "to": "b1"},
                      {"from": "b1", "to": "jn"}])
            env.router.responses = []
            outcome, run, nodes = await run_workflow(
                env, wf, payload={"nums": [1, 2, 3, 4]})
            assert outcome == "completed"
            assert nodes["jn"].output == expected, agg
    finally:
        _unregister_tool("wf_num")


# ---------- workflow 节点（子流程协同）----------

async def _fast_sleep(*_a):
    return None


async def _echo(ctx, **kw):
    """通用回显工具：handler(ctx, **args) 惯例（引擎 await 返回值）。"""
    return {"echo": kw.get("v")}


async def _auto_exec_enqueue(monkeypatch, wf_mod):
    """enqueue 替换为立即执行：workflow run 创建即执行（模拟 worker）。"""
    async def _auto(tenant_id, run_id, kind="agent", **kw):
        if kind == "workflow":
            await WorkflowEngine(tenant_id, run_id).execute()
    monkeypatch.setattr(RunQueue, "enqueue", _auto)


async def test_engine_workflow_node_sync_subflow(wf_env, monkeypatch):
    """workflow 节点同步调用：A→B 子流程等待完成并聚合输出。"""
    from thor.execution import workflow as wf_mod
    env = wf_env
    monkeypatch.setattr(wf_mod.asyncio, "sleep", _fast_sleep)
    await _auto_exec_enqueue(monkeypatch, wf_mod)
    _register_tool("wf_echo", _echo)
    try:
        sub = await make_workflow(env.factory, "sub-b", nodes=[
            {"id": "b1", "name": "处理", "type": "tool",
             "tool_name": "wf_echo", "args": {"v": "{{trigger.from}}"}},
        ], edges=[])
        wf = await make_workflow(env.factory, "main-a", nodes=[
            {"id": "w1", "name": "调子流程", "type": "workflow",
             "workflow_id": sub.id,
             "payload": {"from": "{{trigger.msg}}"}, "wait": True},
        ], edges=[])
        # start 即触发立即执行：A 内部创建 B 并同步等待其完成
        async with env.factory() as db:
            run_a = await WorkflowEngine.start(
                db, tenant_id=TENANT, workflow=wf, payload={"msg": "hello"})
        async with env.factory() as db:
            ra = await db.get(WorkflowRun, run_a.id)
            rb = await db.scalar(select(WorkflowRun).where(
                WorkflowRun.trigger == "subworkflow"))
            rows = (await db.execute(select(WorkflowNodeRun).where(
                WorkflowNodeRun.run_id == run_a.id))).scalars().all()
        assert ra.status == "completed"
        assert rb.status == "completed"
        assert rb.parent_run_id == run_a.id
        assert rb.parent_node_id == "w1"
        parent_invocation = await db.get(ExecutionInvocation, ra.invocation_id)
        child_invocation = await db.get(ExecutionInvocation, rb.invocation_id)
        # payload 模板已用父流程 trigger 渲染
        assert rb.trigger_payload == {"from": "hello"}
        assert child_invocation.parent_invocation_id == parent_invocation.id
        assert child_invocation.root_invocation_id == parent_invocation.root_invocation_id
        assert child_invocation.application_id == parent_invocation.application_id
        assert child_invocation.environment == parent_invocation.environment
        assert child_invocation.task_revision == parent_invocation.task_revision
        assert child_invocation.callsite_id == f"workflow-node:{wf.id}:w1"
        assert child_invocation.iteration_path == "w1"
        out = rows[0].output
        assert out["status"] == "completed"
        assert out["run_id"] == rb.id
        assert out["outputs"]["b1"] == {"echo": "hello"}
        assert out["count"] == 1
    finally:
        _unregister_tool("wf_echo")


async def test_engine_workflow_node_suspends_and_resumes_without_duplicate(
        wf_env):
    """父流程不轮询：挂起释放 Worker，子完成后恢复原节点。"""
    from thor.domain.execution_wait_models import ExecutionWait

    env = wf_env
    sub = await make_workflow(env.factory, "durable-child", nodes=[
        {"id": "done", "type": "condition", "expression": "1 == 1"},
    ], edges=[])
    parent_wf = await make_workflow(env.factory, "durable-parent", nodes=[
        {"id": "w1", "name": "等待子流程", "type": "workflow",
         "workflow_id": sub.id, "wait": True, "timeout_sec": 300},
    ], edges=[])
    async with env.factory() as db:
        parent = await WorkflowEngine.start(
            db, tenant_id=TENANT, workflow=parent_wf, payload={})

    outcome = await WorkflowEngine(TENANT, parent.id).execute()
    assert outcome == "waiting"
    async with env.factory() as db:
        parent_row = await db.get(WorkflowRun, parent.id)
        child_rows = list((await db.scalars(select(WorkflowRun).where(
            WorkflowRun.parent_run_id == parent.id))).all())
        node = await db.scalar(select(WorkflowNodeRun).where(
            WorkflowNodeRun.run_id == parent.id,
            WorkflowNodeRun.node_id == "w1"))
        wait = await db.scalar(select(ExecutionWait).where(
            ExecutionWait.parent_execution_id == parent.id,
            ExecutionWait.parent_node_id == "w1"))
    assert parent_row.status == "waiting_children"
    assert parent_row.dispatch_generation == 1
    assert node.status == "waiting"
    assert len(child_rows) == 1
    child = child_rows[0]
    assert wait.status == "pending"
    assert wait.child_execution_id == child.id

    # Even an explicit same-generation retry while the child is pending must
    # reuse the wait/child rather than create a second execution.
    assert await WorkflowEngine(TENANT, parent.id).execute(
        resume=True, dispatch_generation=1) == "waiting"
    async with env.factory() as db:
        children = list((await db.scalars(select(WorkflowRun).where(
            WorkflowRun.parent_run_id == parent.id))).all())
        parent_row = await db.get(WorkflowRun, parent.id)
    assert len(children) == 1
    assert parent_row.dispatch_generation == 2

    assert await WorkflowEngine(TENANT, child.id).execute() == "completed"
    async with env.factory() as db:
        wait = await db.scalar(select(ExecutionWait).where(
            ExecutionWait.parent_execution_id == parent.id))
        parent_row = await db.get(WorkflowRun, parent.id)
    assert wait.status == "ready"
    assert wait.resume_generation == 2
    assert parent_row.status == "waiting_children"

    assert await WorkflowEngine(TENANT, parent.id).execute(
        resume=True, dispatch_generation=2) == "completed"
    async with env.factory() as db:
        parent_row = await db.get(WorkflowRun, parent.id)
        node = await db.scalar(select(WorkflowNodeRun).where(
            WorkflowNodeRun.run_id == parent.id,
            WorkflowNodeRun.node_id == "w1"))
        wait = await db.scalar(select(ExecutionWait).where(
            ExecutionWait.parent_execution_id == parent.id))
    assert parent_row.status == "completed"
    assert node.status == "completed"
    assert node.output == {
        "run_id": child.id, "status": "completed",
        "outputs": {"done": {"result": True}}, "count": 1,
    }
    assert wait.status == "consumed"
    assert wait.consumed_at is not None


async def test_engine_rejects_stale_workflow_resume_generation(wf_env):
    env = wf_env
    workflow = await make_workflow(
        env.factory, "stale-resume", nodes=[], edges=[])
    async with env.factory() as db:
        run = await WorkflowEngine.start(
            db, tenant_id=TENANT, workflow=workflow, payload={})
        stored = await db.get(WorkflowRun, run.id)
        stored.status = "waiting_children"
        stored.dispatch_generation = 3
        await db.commit()

    assert await WorkflowEngine(TENANT, run.id).execute(
        resume=True, dispatch_generation=2) == "stale"
    async with env.factory() as db:
        stored = await db.get(WorkflowRun, run.id)
    assert stored.status == "waiting_children"
    assert stored.dispatch_generation == 3


async def test_engine_rejects_duplicate_generation_after_parent_terminal(
        wf_env):
    env = wf_env
    workflow = await make_workflow(
        env.factory, "terminal-resume", nodes=[
            {"id": "done", "type": "condition", "expression": "1 == 1"},
        ], edges=[])
    async with env.factory() as db:
        run = await WorkflowEngine.start(
            db, tenant_id=TENANT, workflow=workflow, payload={})
        stored = await db.get(WorkflowRun, run.id)
        stored.status = "completed"
        stored.dispatch_generation = 2
        await db.commit()

    assert await WorkflowEngine(TENANT, run.id).execute(
        resume=True, dispatch_generation=2) == "stale"
    async with env.factory() as db:
        stored = await db.get(WorkflowRun, run.id)
    assert stored.status == "completed"
    assert stored.dispatch_generation == 2


async def test_engine_requires_explicit_manual_generation_zero_resume(wf_env):
    env = wf_env
    workflow = await make_workflow(
        env.factory, "manual-resume-fence", nodes=[
            {"id": "done", "type": "condition", "expression": "1 == 1"},
        ], edges=[])
    async with env.factory() as db:
        run = await WorkflowEngine.start(
            db, tenant_id=TENANT, workflow=workflow, payload={})

    assert await WorkflowEngine(TENANT, run.id).execute(
        resume=True, dispatch_generation=0) == "stale"
    async with env.factory() as db:
        stored = await db.get(WorkflowRun, run.id)
        assert stored.status == "queued"

    assert await WorkflowEngine(TENANT, run.id).execute(
        resume=True, manual_resume=True,
        dispatch_generation=0) == "completed"


async def test_engine_rejects_manual_resume_after_terminal(wf_env):
    env = wf_env
    workflow = await make_workflow(
        env.factory, "manual-terminal-fence", nodes=[
            {"id": "done", "type": "condition", "expression": "1 == 1"},
        ], edges=[])
    async with env.factory() as db:
        run = await WorkflowEngine.start(
            db, tenant_id=TENANT, workflow=workflow, payload={})
        stored = await db.get(WorkflowRun, run.id)
        stored.status = "completed"
        await db.commit()

    assert await WorkflowEngine(TENANT, run.id).execute(
        resume=True, manual_resume=True,
        dispatch_generation=0) == "stale"
    async with env.factory() as db:
        stored = await db.get(WorkflowRun, run.id)
    assert stored.status == "completed"


async def test_engine_durable_subflow_failure_resumes_original_failure_path(
        wf_env):
    from thor.domain.execution_wait_models import ExecutionWait

    async def _durable_boom(*_args, **_kwargs):
        raise RuntimeError("durable child failure")

    env = wf_env
    _register_tool("wf_durable_boom", _durable_boom)
    try:
        child_wf = await make_workflow(env.factory, "durable-failing-child", [
            {"id": "boom", "type": "tool",
             "tool_name": "wf_durable_boom"},
        ], [])
        parent_wf = await make_workflow(env.factory, "durable-failing-parent", [
            {"id": "w1", "type": "workflow",
             "workflow_id": child_wf.id, "wait": True},
        ], [])
        async with env.factory() as db:
            parent = await WorkflowEngine.start(
                db, tenant_id=TENANT, workflow=parent_wf)
        assert await WorkflowEngine(TENANT, parent.id).execute() == "waiting"
        async with env.factory() as db:
            child = await db.scalar(select(WorkflowRun).where(
                WorkflowRun.parent_run_id == parent.id))
        assert await WorkflowEngine(TENANT, child.id).execute() == "failed"
        assert await WorkflowEngine(TENANT, parent.id).execute(
            resume=True, dispatch_generation=1) == "failed"
        async with env.factory() as db:
            children = list((await db.scalars(select(WorkflowRun).where(
                WorkflowRun.parent_run_id == parent.id))).all())
            node = await db.scalar(select(WorkflowNodeRun).where(
                WorkflowNodeRun.run_id == parent.id,
                WorkflowNodeRun.node_id == "w1"))
            wait = await db.scalar(select(ExecutionWait).where(
                ExecutionWait.parent_execution_id == parent.id))
        assert len(children) == 1
        assert node.status == "failed"
        assert "durable child failure" in node.error
        assert wait.status == "consumed"
        assert wait.result_status == "failed"
    finally:
        _unregister_tool("wf_durable_boom")


async def test_waiting_node_survives_recoverable_parallel_sibling_failure(
        wf_env):
    from thor.domain.execution_wait_models import ExecutionWait

    async def _recoverable_boom(*_args, **_kwargs):
        raise RuntimeError("recoverable sibling failure")

    env = wf_env
    _register_tool("wf_recoverable_boom", _recoverable_boom)
    try:
        child_wf = await make_workflow(
            env.factory, "parallel-wait-child", [
                {"id": "done", "type": "condition",
                 "expression": "1 == 1"},
            ], [])
        parent_wf = await make_workflow(
            env.factory, "parallel-wait-parent", [
                {"id": "wait", "type": "workflow",
                 "workflow_id": child_wf.id, "wait": True},
                {"id": "boom", "type": "tool",
                 "tool_name": "wf_recoverable_boom"},
                {"id": "recover", "type": "condition",
                 "expression": "1 == 1"},
            ], [{"from": "boom", "to": "recover", "on_error": True}])
        async with env.factory() as db:
            parent = await WorkflowEngine.start(
                db, tenant_id=TENANT, workflow=parent_wf)

        assert await WorkflowEngine(TENANT, parent.id).execute() == "waiting"
        async with env.factory() as db:
            parent_row = await db.get(WorkflowRun, parent.id)
            wait_node = await db.scalar(select(WorkflowNodeRun).where(
                WorkflowNodeRun.run_id == parent.id,
                WorkflowNodeRun.node_id == "wait"))
            child = await db.scalar(select(WorkflowRun).where(
                WorkflowRun.parent_run_id == parent.id))
        assert parent_row.context["wait"]["status"] == "waiting"
        assert wait_node.status == "waiting"

        assert await WorkflowEngine(TENANT, child.id).execute() == "completed"
        assert await WorkflowEngine(TENANT, parent.id).execute(
            resume=True,
            dispatch_generation=parent_row.dispatch_generation,
        ) == "completed"
        async with env.factory() as db:
            wait = await db.scalar(select(ExecutionWait).where(
                ExecutionWait.parent_execution_id == parent.id))
        assert wait.status == "consumed"
    finally:
        _unregister_tool("wf_recoverable_boom")


async def test_engine_workflow_node_async_trigger(wf_env):
    """wait=False：仅入队异步触发子流程，不等待。"""
    env = wf_env
    _register_tool("wf_echo", _echo)
    try:
        sub = await make_workflow(env.factory, "sub-async", nodes=[
            {"id": "b1", "type": "tool", "tool_name": "wf_echo",
             "args": {"v": "{{trigger.from}}"}},
        ], edges=[])
        wf = await make_workflow(env.factory, "main-async", nodes=[
            {"id": "w1", "type": "workflow", "workflow_id": sub.id,
             "payload": {"from": "{{trigger.msg}}"}, "wait": False},
        ], edges=[])
        outcome, run, nodes = await run_workflow(
            env, wf, payload={"msg": "hi"})
        assert outcome == "completed"
        assert nodes["w1"].output["async"] is True
        assert nodes["w1"].output["status"] == "queued"
        async with env.factory() as db:
            rb = await db.scalar(select(WorkflowRun).where(
                WorkflowRun.trigger == "subworkflow"))
            parent_invocation = await db.get(
                ExecutionInvocation, run.invocation_id)
            child_invocation = await db.get(
                ExecutionInvocation, rb.invocation_id)
        assert rb.status == "queued"
        assert rb.trigger_payload == {"from": "hi"}
        assert rb.parent_run_id == run.id
        assert rb.parent_node_id == "w1"
        assert child_invocation.parent_invocation_id == parent_invocation.id
        assert child_invocation.root_invocation_id == parent_invocation.root_invocation_id
        assert child_invocation.callsite_id == f"workflow-node:{wf.id}:w1"
    finally:
        _unregister_tool("wf_echo")


async def test_engine_subflow_failure_propagates(wf_env, monkeypatch):
    """子流程失败 → workflow 节点失败 → 父流程失败。"""
    from thor.execution import workflow as wf_mod
    env = wf_env
    monkeypatch.setattr(wf_mod.asyncio, "sleep", _fast_sleep)
    await _auto_exec_enqueue(monkeypatch, wf_mod)

    async def _boom(*_args, **_kw):
        raise RuntimeError("子流程内部故障")
    _register_tool("wf_boom", _boom)
    try:
        sub = await make_workflow(env.factory, "sub-fail", nodes=[
            {"id": "b1", "type": "tool", "tool_name": "wf_boom"},
        ], edges=[])
        wf = await make_workflow(env.factory, "main-fail", nodes=[
            {"id": "w1", "type": "workflow", "workflow_id": sub.id},
        ], edges=[])
        async with env.factory() as db:
            run_a = await WorkflowEngine.start(
                db, tenant_id=TENANT, workflow=wf, payload={})
        async with env.factory() as db:
            ra = await db.get(WorkflowRun, run_a.id)
            rb = await db.scalar(select(WorkflowRun).where(
                WorkflowRun.trigger == "subworkflow"))
            row = (await db.execute(select(WorkflowNodeRun).where(
                WorkflowNodeRun.run_id == run_a.id))).scalars().first()
        assert ra.status == "failed"
        assert rb.status == "failed"
        assert row.status == "failed"
        # 父节点错误含子流程失败链（根因在子流程节点行）
        assert "子流程" in (row.error or "")
        assert "sub-fail" in (row.error or "")
        assert "内部故障" in (ra.error or "")  # run.error 聚合根因
        async with env.factory() as db:
            b_rows = (await db.execute(select(WorkflowNodeRun).where(
                WorkflowNodeRun.run_id == rb.id))).scalars().all()
        assert "内部故障" in (b_rows[0].error or "")
    finally:
        _unregister_tool("wf_boom")


async def test_engine_on_complete_trigger(wf_env):
    """流程 completed 后按 on_complete 异步触发联动流程。"""
    env = wf_env
    _register_tool("wf_echo", _echo)
    try:
        target = await make_workflow(env.factory, "follow-up", nodes=[
            {"id": "b1", "type": "tool", "tool_name": "wf_echo",
             "args": {"v": "{{trigger.note}}"}},
        ], edges=[])
        wf = await make_workflow(env.factory, "main-done", nodes=[
            {"id": "n1", "type": "tool", "tool_name": "wf_echo",
             "args": {"v": "{{trigger.msg}}"}},
        ], edges=[], on_complete=[
            {"workflow_id": target.id,
             "payload": {"note": "{{n1.output.echo}}"}}])
        outcome, run, _ = await run_workflow(env, wf, payload={"msg": "x"})
        assert outcome == "completed"
        async with env.factory() as db:
            rb = await db.scalar(select(WorkflowRun).where(
                WorkflowRun.trigger == "on_complete"))
            parent_invocation = await db.get(
                ExecutionInvocation, run.invocation_id)
            child_invocation = await db.get(
                ExecutionInvocation, rb.invocation_id)
        assert rb is not None
        assert rb.status == "queued"
        assert rb.parent_run_id == run.id
        assert child_invocation.parent_invocation_id == parent_invocation.id
        assert child_invocation.root_invocation_id == parent_invocation.root_invocation_id
        assert child_invocation.callsite_id == f"workflow-on-complete:{wf.id}"
        # 联动 payload 模板用已完成节点输出渲染（json_mode 整体值语义）
        assert rb.trigger_payload == {"note": "x"}
        # 自触发防护：指向自身的 on_complete 被跳过
        self_wf = await make_workflow(env.factory, "self-done", nodes=[
            {"id": "n1", "type": "tool", "tool_name": "wf_echo",
             "args": {"v": "x"}},
        ], edges=[])
        async with env.factory() as s:
            sw = await s.get(WorkflowDef, self_wf.id)
            sw.on_complete = [{"workflow_id": sw.id, "payload": {}}]
            await s.commit()
        outcome2, _, _ = await run_workflow(env, self_wf, payload={})
        assert outcome2 == "completed"
        async with env.factory() as db:
            cnt = (await db.execute(select(WorkflowRun).where(
                WorkflowRun.trigger == "on_complete"))).scalars().all()
        assert len(cnt) == 1  # 未新增自触发 run
    finally:
        _unregister_tool("wf_echo")


async def test_engine_workflow_depth_limit(wf_env, monkeypatch):
    """workflow 嵌套深度超限：拒绝执行并向上传播失败。"""
    from thor.execution import workflow as wf_mod
    env = wf_env
    monkeypatch.setattr(WorkflowEngine, "MAX_WORKFLOW_DEPTH", 2)
    monkeypatch.setattr(wf_mod.asyncio, "sleep", _fast_sleep)
    await _auto_exec_enqueue(monkeypatch, wf_mod)
    _register_tool("wf_echo", _echo)
    try:
        d = await make_workflow(env.factory, "wf-d", nodes=[
            {"id": "d1", "type": "tool", "tool_name": "wf_echo"}],
            edges=[])
        c = await make_workflow(env.factory, "wf-c", nodes=[
            {"id": "c1", "type": "workflow", "workflow_id": d.id}],
            edges=[])
        b = await make_workflow(env.factory, "wf-b", nodes=[
            {"id": "b1", "type": "workflow", "workflow_id": c.id}],
            edges=[])
        a = await make_workflow(env.factory, "wf-a", nodes=[
            {"id": "a1", "type": "workflow", "workflow_id": b.id}],
            edges=[])
        async with env.factory() as db:
            run_a = await WorkflowEngine.start(
                db, tenant_id=TENANT, workflow=a, payload={})
        async with env.factory() as db:
            ra = await db.get(WorkflowRun, run_a.id)
            row = (await db.execute(select(WorkflowNodeRun).where(
                WorkflowNodeRun.run_id == run_a.id))).scalars().first()
            runs = (await db.execute(select(WorkflowRun).where(
                WorkflowRun.trigger == "subworkflow"))).scalars().all()
        assert ra.status == "failed"
        assert row.status == "failed"
        assert "嵌套深度" in (row.error or "")
        # 深度 2 内创建了 B、C 两个子 run（D 在深度检查处被拒，未创建）
        assert len(runs) == 2
    finally:
        _unregister_tool("wf_echo")


async def test_api_workflow_refs_validate(client, db_session):
    """workflow 节点/on_complete 引用校验：存在性、自引用、跨工作流环。"""
    h = await _admin_auth(client, db_session, "wfr2@x.com")
    user = await db_session.scalar(select(User).where(User.email == "wfr2@x.com"))

    async def _mk(name, nodes, on_complete=None):
        r = await client.post("/v1/workflows", headers=h, json={
            "name": name, "nodes": nodes, "edges": [],
            "on_complete": on_complete or []})
        assert r.status_code == 201, r.text
        return r.json()["id"]

    cond = {"id": "n1", "type": "condition", "expression": "1 > 0"}
    a = await _mk("ref-a", [cond])
    b = await _mk("ref-b", [cond])
    c = await _mk("ref-c", [{"id": "w1", "type": "workflow",
                              "workflow_id": a}])
    # 引用不存在的编排 / 缺 workflow_id → 422
    r = await client.post("/v1/workflows", headers=h, json={
        "name": "ref-bad", "nodes": [{"id": "w1", "type": "workflow",
                                         "workflow_id": "nope"}]})
    assert r.status_code == 422
    r = await client.post("/v1/workflows", headers=h, json={
        "name": "ref-noid", "nodes": [{"id": "w1", "type": "workflow"}]})
    assert r.status_code == 422
    # C 增加引用 B（无环）→ 200
    r = await client.put(f"/v1/workflows/{c}", headers=h, json={
        "name": "ref-c", "nodes": [
            {"id": "w1", "type": "workflow", "workflow_id": a},
            {"id": "w2", "type": "workflow", "workflow_id": b}]})
    assert r.status_code == 200
    # B 引用 C → 跨工作流环 C→B→C → 422
    r = await client.put(f"/v1/workflows/{b}", headers=h, json={
        "name": "ref-b", "nodes": [{"id": "w1", "type": "workflow",
                                       "workflow_id": c}]})
    assert r.status_code == 422 and "成环" in r.json()["detail"]
    # B 恢复 → 200
    r = await client.put(f"/v1/workflows/{b}", headers=h, json={
        "name": "ref-b", "nodes": [cond]})
    assert r.status_code == 200
    # A on_complete → C（C→A 存在）→ 环 → 422
    r = await client.put(f"/v1/workflows/{a}", headers=h, json={
        "name": "ref-a", "nodes": [cond],
        "on_complete": [{"workflow_id": c, "payload": {}}]})
    assert r.status_code == 422 and "成环" in r.json()["detail"]
    # on_complete 指向自身 → 422
    r = await client.put(f"/v1/workflows/{a}", headers=h, json={
        "name": "ref-a", "nodes": [cond],
        "on_complete": [{"workflow_id": a, "payload": {}}]})
    assert r.status_code == 422 and "自身" in r.json()["detail"]
    # 合法 on_complete → 200 且定义返回该字段
    r = await client.put(f"/v1/workflows/{a}", headers=h, json={
        "name": "ref-a", "nodes": [cond],
        "on_complete": [{"workflow_id": b, "payload": {"k": "v"}}]})
    assert r.status_code == 200
    got = (await client.get(f"/v1/workflows/{a}", headers=h)).json()
    assert got["on_complete"][0]["workflow_id"] == b
    # 编辑草稿（已有真实 id）环检测同样生效
    r = await client.post(f"/v1/workflows/{a}/validate", headers=h,
                          json={"name": "ref-a", "nodes": [
                              {"id": "w1", "type": "workflow",
                               "workflow_id": c}]})
    assert r.status_code == 422 and "成环" in r.json()["detail"]
