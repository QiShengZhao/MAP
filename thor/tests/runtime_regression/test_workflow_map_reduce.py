"""批次 F wave-6：workflow 引擎的 map-reduce primitive（动态图第一块）。

对现有节点类型（agent/tool/condition/loop/join/approval/workflow）零改
动——本文件只验证新增的 "map" 节点类型：对 items 列表做有界并发扇出，
reduce 归并结果。设计与失败/resume/Saga 语义见 agent/execution/workflow.py
WorkflowEngine._run_map 的文档字符串（唯一权威来源，这里不复述）。
"""
import asyncio

import pytest
from sqlalchemy import select

from thor.runtime.tools import ToolDef, ToolRegistry
from thor.domain.models import WorkflowNodeRun, WorkflowRun
from thor.execution.workflow import (WorkflowEngine, WorkflowGraph,
                                    WorkflowValidationError)

from thor.tests.runtime_regression.workflow_helpers import (TENANT, make_workflow, run_workflow,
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


# ---------- Saga 补偿（批次F wave-7 任务Q 子任务2） ----------
#
# map 子节点补偿的判定/渲染语义见 agent/execution/workflow.py
# WorkflowEngine._run_saga_compensation 与 _run_map 文档字符串第 5 条
# （唯一权威来源，这里不复述）。CFG_ON 用法与 test_workflow_saga.py 一致
# （无 id 的哨兵节点承载 compensate_on_failure 开关）。

CFG_ON = {"compensate_on_failure": True}


async def test_saga_compensates_map_children_in_reverse_order(wf_env):
    """整体失败触发 Saga：map 内已完成的子节点实例按完成逆序补偿，
    compensation 的 args 模板按该实例当时的上下文（item/index）渲染。"""
    env = wf_env
    comp_calls = []

    async def _item(ctx, item):
        return {"processed": item}

    async def _comp(ctx, item):
        comp_calls.append(item)
        return {"ok": True}

    async def _boom(ctx):
        raise RuntimeError("downstream failure")

    _register_tool("wf_map_saga_item", _item)
    _register_tool("wf_map_saga_comp", _comp)
    _register_tool("wf_map_saga_boom", _boom)
    try:
        wf = await make_workflow(env.factory, "saga-map-reverse", nodes=[
            CFG_ON,
            {"id": "m", "name": "扇出", "type": "map",
             "items": "{{trigger.items}}", "body": ["b"],
             "max_concurrency": 1},  # 串行化，保证完成顺序确定
            {"id": "b", "name": "处理", "type": "tool",
             "tool_name": "wf_map_saga_item",
             "args": {"item": "{{m.output.item}}"},
             "compensation": {"tool": "wf_map_saga_comp",
                              "args": {"item": "{{m.output.item}}"}}},
            {"id": "boom", "name": "故障", "type": "tool",
             "tool_name": "wf_map_saga_boom"},
        ], edges=[{"from": "m", "to": "boom"}])

        outcome, run, nodes = await run_workflow(
            env, wf, payload={"items": [10, 20, 30]})

        assert outcome == "failed"
        assert nodes["m"].status == "completed"
        assert nodes["boom"].status == "failed"
        # 完成顺序 10 -> 20 -> 30；补偿逆序 30 -> 20 -> 10
        assert comp_calls == [30, 20, 10]
        saga = run.context["__saga_compensation__"]
        assert saga["compensated"] == ["b#m:2", "b#m:1", "b#m:0"]
        assert saga["compensation_failed"] == []
    finally:
        _unregister_tool("wf_map_saga_item")
        _unregister_tool("wf_map_saga_comp")
        _unregister_tool("wf_map_saga_boom")


async def test_saga_map_fail_fast_only_compensates_completed_elements(wf_env):
    """fail-fast：已完成的元素参与补偿；失败的、从未派发的元素不参与。"""
    env = wf_env
    comp_calls = []

    async def _maybe_boom(ctx, item):
        if item == 2:
            return {"error": "boom-2"}
        return {"item": item}

    async def _comp(ctx, item):
        comp_calls.append(item)
        return {"ok": True}

    _register_tool("wf_map_saga_ff", _maybe_boom)
    _register_tool("wf_map_saga_ff_comp", _comp)
    try:
        wf = await make_workflow(env.factory, "saga-map-failfast", nodes=[
            CFG_ON,
            {"id": "m", "name": "扇出", "type": "map",
             "items": "{{trigger.items}}", "body": ["b"],
             "max_concurrency": 1},
            {"id": "b", "name": "处理", "type": "tool",
             "tool_name": "wf_map_saga_ff",
             "args": {"item": "{{m.output.item}}"},
             "compensation": {"tool": "wf_map_saga_ff_comp",
                              "args": {"item": "{{m.output.item}}"}}},
        ], edges=[])

        outcome, run, nodes = await run_workflow(
            env, wf, payload={"items": [1, 2, 3, 4]})

        assert outcome == "failed"
        assert nodes["m"].status == "failed"
        assert nodes["b#m:0"].status == "completed"
        assert nodes["b#m:1"].status == "failed"
        assert "b#m:2" not in nodes  # 3/4 从未派发
        assert "b#m:3" not in nodes
        saga = run.context["__saga_compensation__"]
        assert saga["compensated"] == ["b#m:0"]
        assert saga["compensation_failed"] == []
        assert comp_calls == [1]
    finally:
        _unregister_tool("wf_map_saga_ff")
        _unregister_tool("wf_map_saga_ff_comp")


async def test_saga_map_continue_on_error_compensates_only_successes(wf_env):
    """continue_on_error=True：失败元素从未 completed，不补偿；
    成功元素即便 map 节点自身已 completed，整体工作流后续失败时仍要补偿。"""
    env = wf_env
    comp_calls = []

    async def _partial(ctx, item):
        if item == 2:
            return {"error": "boom-2"}
        return {"item": item}

    async def _comp(ctx, item):
        comp_calls.append(item)
        return {"ok": True}

    async def _boom(ctx):
        raise RuntimeError("downstream failure")

    _register_tool("wf_map_saga_coe", _partial)
    _register_tool("wf_map_saga_coe_comp", _comp)
    _register_tool("wf_map_saga_coe_boom", _boom)
    try:
        wf = await make_workflow(env.factory, "saga-map-coe", nodes=[
            CFG_ON,
            {"id": "m", "name": "扇出", "type": "map",
             "items": "{{trigger.items}}", "body": ["b"],
             "max_concurrency": 3, "continue_on_error": True},
            {"id": "b", "name": "处理", "type": "tool",
             "tool_name": "wf_map_saga_coe",
             "args": {"item": "{{m.output.item}}"},
             "compensation": {"tool": "wf_map_saga_coe_comp",
                              "args": {"item": "{{m.output.item}}"}}},
            {"id": "boom", "name": "故障", "type": "tool",
             "tool_name": "wf_map_saga_coe_boom"},
        ], edges=[{"from": "m", "to": "boom"}])

        outcome, run, nodes = await run_workflow(
            env, wf, payload={"items": [1, 2, 3]})

        assert outcome == "failed"
        assert nodes["m"].status == "completed"  # continue_on_error 不失败
        assert nodes["boom"].status == "failed"
        assert nodes["b#m:1"].status == "failed"  # item 2 失败元素
        saga = run.context["__saga_compensation__"]
        assert set(saga["compensated"]) == {"b#m:0", "b#m:2"}
        assert "b#m:1" not in saga["compensated"]
        assert saga["compensation_failed"] == []
        assert set(comp_calls) == {1, 3}
    finally:
        _unregister_tool("wf_map_saga_coe")
        _unregister_tool("wf_map_saga_coe_comp")
        _unregister_tool("wf_map_saga_coe_boom")


async def test_saga_map_resume_rebuilds_ledger_for_prior_completions(wf_env):
    """resume：崩溃前已完成的子实例（本进程从未执行过 _execute_node）也要
    能参与补偿，args 从持久化的 row.input["ctx"] 还原渲染，不是空/缺省值。
    """
    env = wf_env
    comp_calls = []

    async def _resume_item(ctx, item):
        if item == "c":
            return {"error": "boom-c"}
        return {"item": item}

    async def _comp(ctx, item):
        comp_calls.append(item)
        return {"ok": True}

    _register_tool("wf_map_saga_resume", _resume_item)
    _register_tool("wf_map_saga_resume_comp", _comp)
    try:
        wf = await make_workflow(env.factory, "saga-map-resume", nodes=[
            CFG_ON,
            {"id": "m", "name": "扇出", "type": "map",
             "items": "{{trigger.items}}", "body": ["b"],
             "max_concurrency": 1},
            {"id": "b", "name": "处理", "type": "tool",
             "tool_name": "wf_map_saga_resume",
             "args": {"item": "{{m.output.item}}"},
             "compensation": {"tool": "wf_map_saga_resume_comp",
                              "args": {"item": "{{m.output.item}}"}}},
        ], edges=[])
        async with env.factory() as db:
            run = await WorkflowEngine.start(
                db, tenant_id=TENANT, workflow=wf,
                payload={"items": ["a", "b", "c"]})
        # 模拟"崩溃前已完成第 1 个元素（index 0 = 'a'）"：预先落库一条已
        # 完成的子实例行，input["ctx"] 还原 _execute_node 当时会写入的同
        # 一份渲染上下文（含 map 自身的 item/index，补偿模板要用它）。
        async with env.factory() as db:
            db.add(WorkflowNodeRun(
                tenant_id=TENANT, run_id=run.id, workflow_id=wf.id,
                node_id="b#m:0", node_name="处理 元素1", node_type="tool",
                status="completed", output={"item": "a"}, iter=1,
                input={"ctx": {"m": {"status": "completed", "output": {
                    "item": "a", "index": 0, "count": 3}}}}))
            await db.commit()

        outcome = await WorkflowEngine(TENANT, run.id).execute()
        async with env.factory() as db:
            run2 = await db.get(WorkflowRun, run.id)
            rows = (await db.execute(select(WorkflowNodeRun).where(
                WorkflowNodeRun.run_id == run.id))).scalars().all()
        nodes = {r.node_id: r for r in rows}

        assert outcome == "failed"
        assert nodes["m"].status == "failed"  # 'c' fail-fast
        assert nodes["b#m:0"].status == "completed"  # 恢复前已完成
        assert nodes["b#m:1"].status == "completed"  # 本次新完成
        assert nodes["b#m:2"].status == "failed"
        saga = run2.context["__saga_compensation__"]
        # 本次新完成的 'b'（index1）比崩溃前就完成的 'a'（index0）更晚
        # 完成，补偿逆序中排在前面
        assert saga["compensated"] == ["b#m:1", "b#m:0"]
        assert comp_calls == ["b", "a"]
    finally:
        _unregister_tool("wf_map_saga_resume")
        _unregister_tool("wf_map_saga_resume_comp")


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
