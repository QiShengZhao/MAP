"""批次 F · agent→图方向：``trigger_workflow`` / ``workflow_preview`` 工具。

覆盖：
- 触发成功返回 run_id/status（wait=False）
- 跨租户触发被拒（不抛裸异常，返回 error）
- 递归深度护栏拒绝（inputs.__trigger_depth__ 继承 +1，> 3 拒绝）
- wait=True 完成路径：轮询到终态后返回 output
- wait=True 超时路径：返回当前状态而不是抛异常
- workflow_preview 返回图结构/风险摘要，且同样做跨租户校验

复用 ``agent.execution.workflow.WorkflowEngine.start`` 作为触发入口（与
``routes_workflow.trigger_workflow`` 手动触发走同一条路），不 new 引擎对象
绕过队列/权限；``RunQueue.enqueue`` 用 wf_env 同款方式 monkeypatch 成
no-op，避免真的起 worker——测试只关心本工具的契约行为。
"""
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor.domain.execution_wait_models import ExecutionWait
from thor.domain.models import Run, WorkflowDef, WorkflowRun

TENANT_A = "wf-tool-tenant-a"
TENANT_B = "wf-tool-tenant-b"


async def _add(factory, obj):
    async with factory() as s:
        s.add(obj)
        await s.commit()
    return obj


async def make_workflow(factory, tenant_id, name="wf", enabled=True):
    return await _add(factory, WorkflowDef(
        tenant_id=tenant_id, name=name, nodes=[], edges=[], enabled=enabled))


@pytest.fixture
async def wf_tool_env(db_engine, redis, monkeypatch):
    """最小化 workflow 触发环境：只做 start()，不真的跑 worker。"""
    from thor.execution import workflow as wf_mod
    from thor.scheduling.queue import RunQueue
    from thor_platform import db as db_mod

    factory = async_sessionmaker(db_engine, expire_on_commit=False)

    @asynccontextmanager
    async def _factory():
        async with factory() as s:
            yield s

    async def _get_redis():
        return redis

    monkeypatch.setattr(db_mod, "session_factory", _factory)
    monkeypatch.setattr(db_mod, "SessionLocal", factory)

    async def _no_enqueue(*a, **kw):
        return True
    monkeypatch.setattr(RunQueue, "enqueue", _no_enqueue)

    return SimpleNamespace(factory=factory)


def _ctx(db, tenant_id, user_id="u-1"):
    from thor.runtime.tools import ToolContext

    async def _emit(*a, **kw):
        return None

    return ToolContext(
        tenant_id=tenant_id, run_id="agent-run-1", session_id="session-1",
        db=db, emit=_emit, usage=None, workspace_id="", user_id=user_id)


# ---------------------------------------------------------------- 触发成功

async def test_trigger_workflow_returns_run_id(wf_tool_env):
    import thor.runtime.tools as tools_mod

    wf = await make_workflow(wf_tool_env.factory, TENANT_A)
    async with wf_tool_env.factory() as db:
        ctx = _ctx(db, TENANT_A)
        out = await tools_mod.trigger_workflow(ctx, workflow_id=wf.id,
                                               inputs={"foo": "bar"})
        await db.commit()

    assert "run_id" in out
    assert out["status"] == "queued"

    async with wf_tool_env.factory() as db:
        run = await db.get(WorkflowRun, out["run_id"])
        assert run is not None
        assert run.tenant_id == TENANT_A
        assert run.trigger_payload["foo"] == "bar"
        assert run.trigger_payload["__trigger_depth__"] == 1
        assert await db.scalar(select(func.count()).select_from(Run)) == 0
        assert await db.scalar(select(func.count()).select_from(
            ExecutionWait).where(
                ExecutionWait.parent_execution_kind == "run")) == 0


# ---------------------------------------------------------------- 跨租户拒绝

async def test_trigger_workflow_rejects_cross_tenant(wf_tool_env):
    import thor.runtime.tools as tools_mod

    wf = await make_workflow(wf_tool_env.factory, TENANT_A)
    async with wf_tool_env.factory() as db:
        ctx = _ctx(db, TENANT_B)   # 跨租户
        out = await tools_mod.trigger_workflow(ctx, workflow_id=wf.id,
                                               inputs={})

    assert "error" in out
    async with wf_tool_env.factory() as db:
        rows = (await db.execute(select(WorkflowRun).where(
            WorkflowRun.workflow_id == wf.id))).scalars().all()
        assert rows == []   # 拒绝时不应该创建 run


# ---------------------------------------------------------------- 深度护栏

async def test_trigger_workflow_rejects_recursion_depth(wf_tool_env):
    import thor.runtime.tools as tools_mod

    wf = await make_workflow(wf_tool_env.factory, TENANT_A)
    async with wf_tool_env.factory() as db:
        ctx = _ctx(db, TENANT_A)
        out = await tools_mod.trigger_workflow(
            ctx, workflow_id=wf.id, inputs={"__trigger_depth__": 3})

    assert "error" in out
    assert "depth" in out["error"]
    async with wf_tool_env.factory() as db:
        rows = (await db.execute(select(WorkflowRun).where(
            WorkflowRun.workflow_id == wf.id))).scalars().all()
        assert rows == []   # 深度超限时也不应该创建 run


# ---------------------------------------------------------------- wait=True

async def test_trigger_workflow_wait_completes(wf_tool_env, monkeypatch):
    import thor.runtime.tools as tools_mod

    wf = await make_workflow(wf_tool_env.factory, TENANT_A)

    async def fake_sleep(_):
        # 模拟 worker 在下一次轮询前把 run 跑完
        async with wf_tool_env.factory() as db2:
            run2 = (await db2.execute(select(WorkflowRun).where(
                WorkflowRun.workflow_id == wf.id))).scalars().first()
            run2.status = "completed"
            run2.context = {"n1": {"status": "completed",
                                   "output": {"x": 1}}}
            await db2.commit()

    monkeypatch.setattr(tools_mod.asyncio, "sleep", fake_sleep)

    async with wf_tool_env.factory() as db:
        ctx = _ctx(db, TENANT_A)
        out = await tools_mod.trigger_workflow(
            ctx, workflow_id=wf.id, inputs={}, wait=True)

    assert out["status"] == "completed"
    assert out["output"]["n1"]["output"]["x"] == 1


async def test_trigger_workflow_wait_timeout_returns_current_status(
        wf_tool_env, monkeypatch):
    import thor.runtime.tools as tools_mod

    wf = await make_workflow(wf_tool_env.factory, TENANT_A)

    # 加速轮询：不改变行为语义，只压缩超时/间隔常量，避免测试真的等 300s。
    monkeypatch.setattr(tools_mod, "_TRIGGER_WAIT_TIMEOUT_S", 0.03)
    monkeypatch.setattr(tools_mod, "_TRIGGER_WAIT_POLL_S", 0.01)

    async with wf_tool_env.factory() as db:
        ctx = _ctx(db, TENANT_A)
        out = await tools_mod.trigger_workflow(
            ctx, workflow_id=wf.id, inputs={}, wait=True)

    # run 从未被置为终态（RunQueue.enqueue 是 no-op，没有 worker 跑它）
    assert out["status"] not in ("completed", "failed", "cancelled")
    assert "run_id" in out   # 超时返回当前状态，而不是抛异常


# ---------------------------------------------------------------- preview

async def test_workflow_preview_returns_graph_summary(wf_tool_env):
    import thor.runtime.tools as tools_mod

    wf = await make_workflow(wf_tool_env.factory, TENANT_A)
    async with wf_tool_env.factory() as db:
        ctx = _ctx(db, TENANT_A)
        out = await tools_mod.workflow_preview(ctx, workflow_id=wf.id)

    assert out["workflow_id"] == wf.id
    assert out["node_count"] == 0
    assert "risk_summary" in out


async def test_workflow_preview_rejects_cross_tenant(wf_tool_env):
    import thor.runtime.tools as tools_mod

    wf = await make_workflow(wf_tool_env.factory, TENANT_A)
    async with wf_tool_env.factory() as db:
        ctx = _ctx(db, TENANT_B)
        out = await tools_mod.workflow_preview(ctx, workflow_id=wf.id)

    assert "error" in out
