"""批次 F wave-6：workflow 引擎的 map-reduce primitive（动态图第一块）。

对现有节点类型（agent/tool/condition/loop/join/approval/workflow）零改
动——本文件只验证新增的 "map" 节点类型：对 items 列表做有界并发扇出，
reduce 归并结果。设计与失败/resume/Saga 语义见 app/execution/workflow.py
WorkflowEngine._run_map 的文档字符串（唯一权威来源，这里不复述）。
"""
import asyncio

import pytest
from sqlalchemy import select

from agent.runtime.tools import ToolDef, ToolRegistry
from app.domain.models import WorkflowNodeRun, WorkflowRun
from app.execution.workflow import (WorkflowEngine, WorkflowGraph,
                                    WorkflowValidationError)

from tests.test_workflow import (TENANT, make_workflow, run_workflow,
                                 wf_env)  # noqa: F401  (fixture 复用)


def _register_tool(name, handler):
    ToolRegistry._tools[name] = ToolDef(
        name, {"name": name, "description": "", "parameters": {}}, handler)


def _unregister_tool(name):
    ToolRegistry._tools.pop(name, None)


# ---------- 图校验 ----------

def test_graph_validate_map_rules():
    # 缺 items
    with pytest.raises(WorkflowValidationError):
        WorkflowGraph(
            [{"id": "m", "type": "map", "body": ["b"]},
             {"id": "b", "type": "tool", "tool_name": "x"}], []).validate()
    # 缺 body / body 为空
    with pytest.raises(WorkflowValidationError):
        WorkflowGraph(
            [{"id": "m", "type": "map", "items": "{{trigger.l}}"}],
            []).validate()
    # body 引用不存在的节点
    with pytest.raises(WorkflowValidationError):
        WorkflowGraph(
            [{"id": "m", "type": "map", "items": "{{trigger.l}}",
              "body": ["nope"]}], []).validate()
    # body 节点类型不支持（loop）
    with pytest.raises(WorkflowValidationError):
        WorkflowGraph(
            [{"id": "m", "type": "map", "items": "{{trigger.l}}",
              "body": ["lp"]},
             {"id": "lp", "type": "loop", "items": "{{trigger.l}}"}],
            []).validate()
    # body 节点被图中的边引用（不允许，body 是私有子图）
    with pytest.raises(WorkflowValidationError):
        WorkflowGraph(
            [{"id": "m", "type": "map", "items": "{{trigger.l}}",
              "body": ["b"]},
             {"id": "b", "type": "tool", "tool_name": "x"},
             {"id": "c", "type": "tool", "tool_name": "x"}],
            [{"from": "b", "to": "c"}]).validate()
    # max_concurrency 越界
    with pytest.raises(WorkflowValidationError):
        WorkflowGraph(
            [{"id": "m", "type": "map", "items": "{{trigger.l}}",
              "body": ["b"], "max_concurrency": 999},
             {"id": "b", "type": "tool", "tool_name": "x"}], []).validate()
    # reduce 非法值
    with pytest.raises(WorkflowValidationError):
        WorkflowGraph(
            [{"id": "m", "type": "map", "items": "{{trigger.l}}",
              "body": ["b"], "reduce": "median"},
             {"id": "b", "type": "tool", "tool_name": "x"}], []).validate()
    # 合法定义：validate 不抛
    WorkflowGraph(
        [{"id": "m", "type": "map", "items": "{{trigger.l}}",
          "body": ["b"], "max_concurrency": 3},
         {"id": "b", "type": "tool", "tool_name": "x"}], []).validate(
        tools={"x"})


# ---------- 引擎执行 ----------

async def test_engine_map_empty_items(wf_env):
    """items 渲染为空列表：map 直接完成，无子节点执行。"""
    env = wf_env

    async def _echo(ctx, item):
        raise AssertionError("空列表不应执行 body")

    _register_tool("wf_map_echo", _echo)
    try:
        wf = await make_workflow(env.factory, "map-empty", nodes=[
            {"id": "m", "name": "扇出", "type": "map",
             "items": "{{trigger.items}}", "body": ["b"]},
            {"id": "b", "name": "处理", "type": "tool",
             "tool_name": "wf_map_echo", "args": {"item": "{{m.output.item}}"}},
        ], edges=[])
        outcome, run, nodes = await run_workflow(env, wf, payload={"items": []})
        assert outcome == "completed"
        assert nodes["m"].output == {"results": [], "errors": [], "count": 0}
    finally:
        _unregister_tool("wf_map_echo")


async def test_engine_map_fanout_reduce_collect(wf_env):
    """正常扇出归并：并发执行但结果按 items 原序收集。"""
    env = wf_env
    seen = []

    async def _echo(ctx, item):
        seen.append(item)
        await asyncio.sleep(0)  # 制造交错，验证仍按序收集而非按完成序
        return {"echo": f"{item}-ok"}

    _register_tool("wf_map_echo", _echo)
    try:
        wf = await make_workflow(env.factory, "map-fanout", nodes=[
            {"id": "m", "name": "扇出", "type": "map",
             "items": "{{trigger.skus}}", "body": ["b"],
             "max_concurrency": 5},
            {"id": "b", "name": "处理", "type": "tool",
             "tool_name": "wf_map_echo",
             "args": {"item": "{{m.output.item}}"}},
        ], edges=[])
        outcome, run, nodes = await run_workflow(
            env, wf, payload={"skus": ["s1", "s2", "s3"]})
        assert outcome == "completed"
        assert set(seen) == {"s1", "s2", "s3"}
        assert nodes["m"].output["count"] == 3
        assert nodes["m"].output["errors"] == [None, None, None]
        assert nodes["m"].output["results"] == [
            {"echo": "s1-ok"}, {"echo": "s2-ok"}, {"echo": "s3-ok"}]
        # 子实例行以 `#` 分隔 key 落库，且互不串扰
        insts = sorted(k for k in nodes if k.startswith("b#m:"))
        assert len(insts) == 3
        for i, key in enumerate(insts):
            assert nodes[key].status == "completed"
    finally:
        _unregister_tool("wf_map_echo")


async def test_engine_map_items_not_list_fails(wf_env):
    """items 表达式渲染出非 list：节点失败（不静默兜底成单元素列表）。"""
    env = wf_env
    _register_tool("wf_map_echo", lambda ctx, item: {"echo": item})
    try:
        wf = await make_workflow(env.factory, "map-bad-items", nodes=[
            {"id": "m", "name": "扇出", "type": "map",
             "items": "{{trigger.not_a_list}}", "body": ["b"]},
            {"id": "b", "name": "处理", "type": "tool",
             "tool_name": "wf_map_echo", "args": {"item": "{{m.output.item}}"}},
        ], edges=[])
        outcome, run, nodes = await run_workflow(
            env, wf, payload={"not_a_list": {"x": 1}})
        assert outcome == "failed"
        assert nodes["m"].status == "failed"
        assert "list" in nodes["m"].error
    finally:
        _unregister_tool("wf_map_echo")


async def test_engine_map_max_concurrency_enforced(wf_env):
    """max_concurrency 生效：并发峰值不超过配置值（计数器断言）。"""
    env = wf_env
    current = {"n": 0, "peak": 0}

    async def _slow(ctx, item):
        current["n"] += 1
        current["peak"] = max(current["peak"], current["n"])
        await asyncio.sleep(0.03)
        current["n"] -= 1
        return {"item": item}

    _register_tool("wf_map_slow", _slow)
    try:
        wf = await make_workflow(env.factory, "map-conc", nodes=[
            {"id": "m", "name": "扇出", "type": "map",
             "items": "{{trigger.items}}", "body": ["b"],
             "max_concurrency": 2},
            {"id": "b", "name": "处理", "type": "tool",
             "tool_name": "wf_map_slow",
             "args": {"item": "{{m.output.item}}"}},
        ], edges=[])
        outcome, run, nodes = await run_workflow(
            env, wf, payload={"items": [1, 2, 3, 4, 5, 6]})
        assert outcome == "completed"
        assert current["peak"] <= 2
        assert current["peak"] >= 1
        assert nodes["m"].output["count"] == 6
    finally:
        _unregister_tool("wf_map_slow")


async def test_engine_map_fail_fast(wf_env):
    """单元素失败 fail-fast：整个 map 节点失败，未开始的元素不再派发。"""
    env = wf_env
    called = []

    async def _boom(ctx, item):
        called.append(item)
        if item == 2:
            return {"error": "boom-2"}
        await asyncio.sleep(0.01)
        return {"item": item}

    _register_tool("wf_map_boom", _boom)
    try:
        wf = await make_workflow(env.factory, "map-failfast", nodes=[
            {"id": "m", "name": "扇出", "type": "map",
             "items": "{{trigger.items}}", "body": ["b"],
             "max_concurrency": 1},  # 串行化，保证确定性断言
            {"id": "b", "name": "处理", "type": "tool",
             "tool_name": "wf_map_boom",
             "args": {"item": "{{m.output.item}}"}},
        ], edges=[])
        outcome, run, nodes = await run_workflow(
            env, wf, payload={"items": [1, 2, 3, 4]})
        assert outcome == "failed"
        assert nodes["m"].status == "failed"
        # max_concurrency=1 保证按序执行：1 成功、2 失败后 fail-fast，
        # 3/4 不应被派发
        assert called == [1, 2]
    finally:
        _unregister_tool("wf_map_boom")


async def test_engine_map_continue_on_error(wf_env):
    """continue_on_error=True：局部失败不阻断其余元素，结果+errors 并存。"""
    env = wf_env

    async def _partial(ctx, item):
        if item == 2:
            return {"error": "boom-2"}
        return {"item": item}

    _register_tool("wf_map_partial", _partial)
    try:
        wf = await make_workflow(env.factory, "map-coe", nodes=[
            {"id": "m", "name": "扇出", "type": "map",
             "items": "{{trigger.items}}", "body": ["b"],
             "max_concurrency": 3, "continue_on_error": True},
            {"id": "b", "name": "处理", "type": "tool",
             "tool_name": "wf_map_partial",
             "args": {"item": "{{m.output.item}}"}},
        ], edges=[])
        outcome, run, nodes = await run_workflow(
            env, wf, payload={"items": [1, 2, 3]})
        assert outcome == "completed"
        assert nodes["m"].status == "completed"
        out = nodes["m"].output
        assert out["count"] == 3
        assert out["results"][0] == {"item": 1}
        assert out["results"][2] == {"item": 3}
        assert out["results"][1] is None
        assert out["errors"][1] is not None
        assert out["errors"][0] is None and out["errors"][2] is None
    finally:
        _unregister_tool("wf_map_partial")


async def test_engine_map_resume_skips_completed(wf_env):
    """resume：已完成的元素实例不重跑（子实例行按 `#child#map:idx` key 复用）。"""
    env = wf_env
    called = []

    async def _echo(ctx, item):
        called.append(item)
        return {"echo": item}

    _register_tool("wf_map_resume", _echo)
    try:
        wf = await make_workflow(env.factory, "map-resume", nodes=[
            {"id": "m", "name": "扇出", "type": "map",
             "items": "{{trigger.items}}", "body": ["b"],
             "max_concurrency": 1},
            {"id": "b", "name": "处理", "type": "tool",
             "tool_name": "wf_map_resume",
             "args": {"item": "{{m.output.item}}"}},
        ], edges=[])
        async with env.factory() as db:
            run = await WorkflowEngine.start(
                db, tenant_id=TENANT, workflow=wf,
                payload={"items": ["a", "b", "c"]})
        # 模拟“崩溃前已完成第 1 个元素（index 0）”：预先落库一条已完成
        # 的子实例行，key 规则与 WorkflowEngine._map_inst_key 对齐
        async with env.factory() as db:
            db.add(WorkflowNodeRun(
                tenant_id=TENANT, run_id=run.id, workflow_id=wf.id,
                node_id="b#m:0", node_name="处理 元素1", node_type="tool",
                status="completed", output={"echo": "a"}, iter=1))
            await db.commit()

        outcome = await WorkflowEngine(TENANT, run.id).execute()
        async with env.factory() as db:
            run2 = await db.get(WorkflowRun, run.id)
            rows = (await db.execute(select(WorkflowNodeRun).where(
                WorkflowNodeRun.run_id == run.id))).scalars().all()
        nodes = {r.node_id: r for r in rows}

        assert outcome == "completed"
        # 预置为 completed 的元素（"a"）不应被重新调用
        assert "a" not in called
        assert set(called) == {"b", "c"}
        assert nodes["m"].output["results"] == [
            {"echo": "a"}, {"echo": "b"}, {"echo": "c"}]
    finally:
        _unregister_tool("wf_map_resume")


async def test_engine_map_reduce_sum(wf_env):
    """reduce=sum：复用既有 _aggregate（join 同款），不新造表达式语言。"""
    env = wf_env

    async def _num(ctx, v):
        return {"value": int(v)}

    _register_tool("wf_map_num", _num)
    try:
        wf = await make_workflow(env.factory, "map-sum", nodes=[
            {"id": "m", "name": "扇出", "type": "map",
             "items": "{{trigger.nums}}", "body": ["b"], "reduce": "sum"},
            {"id": "b", "name": "取值", "type": "tool",
             "tool_name": "wf_map_num", "args": {"v": "{{m.output.item}}"}},
        ], edges=[])
        outcome, run, nodes = await run_workflow(
            env, wf, payload={"nums": [1, 2, 3, 4]})
        assert outcome == "completed"
        assert nodes["m"].output["total"] == 10.0
        assert nodes["m"].output["count"] == 4
        assert nodes["m"].output["errors"] == [None, None, None, None]
    finally:
        _unregister_tool("wf_map_num")
