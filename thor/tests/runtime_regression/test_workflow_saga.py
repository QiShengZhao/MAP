"""批次 F：Saga 补偿接线到 workflow.py（docs/phase2/plan.md §2.2 交付第 3 条）。

engine/graph/dag.py 已经验证过判定逻辑本身（逆序补偿、单点补偿失败不阻断
其余、无声明静默跳过）；这里验证的是接线到生产执行路径 workflow.py 之后
的行为——补偿动作从节点级 ``compensation`` 字段来，事件走现有 ``_emit``
机制落 RunEvent，且 compensate_on_failure 默认关闭时对存量工作流零影响。
"""
from sqlalchemy import select

from thor.domain.models import RunEvent, WorkflowDef
from thor.execution.workflow import WorkflowGraph, WorkflowValidationError
from thor.runtime.tools import ToolDef, ToolRegistry

from thor.tests.runtime_regression.workflow_helpers import (TENANT, make_workflow, run_workflow,
                                 wf_env)  # noqa: F401  (fixture 复用)

pytest_plugins = ()


def _register_tool(name, handler):
    ToolRegistry._tools[name] = ToolDef(
        name, {"name": name, "description": "", "parameters": {}}, handler)


def _unregister_tool(name):
    ToolRegistry._tools.pop(name, None)


async def _events(env, run_id):
    async with env.factory() as db:
        rows = (await db.execute(
            select(RunEvent).where(RunEvent.run_id == run_id)
            .order_by(RunEvent.seq))).scalars().all()
    return rows


CFG_ON = {"compensate_on_failure": True}  # 无 id 的哨兵节点：工作流级配置


# ---------- 1. 失败触发逆序补偿 ----------

async def test_saga_compensates_completed_tool_nodes_in_reverse_order(wf_env):
    env = wf_env
    order = []

    async def _charge(ctx, amount):
        return {"amount": amount}

    async def _refund(ctx, amount):
        order.append(("refund", amount))
        return {"ok": True}

    async def _reserve(ctx, sku):
        return {"sku": sku}

    async def _release(ctx, sku):
        order.append(("release", sku))
        return {"ok": True}

    async def _ship(ctx):
        raise RuntimeError("carrier rejected the label")

    for name, fn in [("wf_charge", _charge), ("wf_refund", _refund),
                     ("wf_reserve", _reserve), ("wf_release", _release),
                     ("wf_ship", _ship)]:
        _register_tool(name, fn)
    try:
        wf = await make_workflow(env.factory, "saga-reverse", nodes=[
            CFG_ON,
            {"id": "charge", "name": "扣款", "type": "tool",
             "tool_name": "wf_charge", "args": {"amount": 100},
             "compensation": {"tool": "wf_refund",
                              "args": {"amount": "{{charge.output.amount}}"}}},
            {"id": "reserve", "name": "占库存", "type": "tool",
             "tool_name": "wf_reserve", "args": {"sku": "X1"},
             "compensation": {"tool": "wf_release",
                              "args": {"sku": "{{reserve.output.sku}}"}}},
            {"id": "ship", "name": "发货", "type": "tool",
             "tool_name": "wf_ship"},
        ], edges=[{"from": "charge", "to": "reserve"},
                  {"from": "reserve", "to": "ship"}])

        outcome, run, nodes = await run_workflow(env, wf)

        assert outcome == "failed"
        assert run.status == "failed"
        assert nodes["charge"].status == "completed"
        assert nodes["reserve"].status == "completed"
        assert nodes["ship"].status == "failed"
        # 完成的逆序：reserve 先于 charge 完成 -> 补偿顺序为 reserve, charge
        assert order == [("release", "X1"), ("refund", 100)]
        saga = run.context.get("__saga_compensation__")
        assert saga["compensated"] == ["reserve", "charge"]
        assert saga["compensation_failed"] == []
    finally:
        for name in ("wf_charge", "wf_refund", "wf_reserve", "wf_release",
                     "wf_ship"):
            _unregister_tool(name)


# ---------- 2. 无声明节点跳过 + 事件 ----------

async def test_saga_skips_node_without_compensation_and_emits_event(wf_env):
    env = wf_env

    async def _noop(ctx):
        return {"ok": True}

    async def _boom(ctx):
        raise RuntimeError("boom")

    _register_tool("wf_noop", _noop)
    _register_tool("wf_boom2", _boom)
    try:
        wf = await make_workflow(env.factory, "saga-skip", nodes=[
            CFG_ON,
            {"id": "t1", "name": "无补偿声明", "type": "tool",
             "tool_name": "wf_noop"},  # 没有 compensation 字段
            {"id": "t2", "name": "故障", "type": "tool",
             "tool_name": "wf_boom2"},
        ], edges=[{"from": "t1", "to": "t2"}])

        outcome, run, nodes = await run_workflow(env, wf)

        assert outcome == "failed"
        saga = run.context.get("__saga_compensation__")
        assert saga["compensated"] == []
        assert saga["compensation_failed"] == []
        events = await _events(env, run.id)
        skipped = [e for e in events if e.type == "saga.compensation.skipped"]
        assert len(skipped) == 1
        assert skipped[0].payload["node"] == "t1"
    finally:
        _unregister_tool("wf_noop")
        _unregister_tool("wf_boom2")


# ---------- 3. 单点补偿失败不阻断其余 + 事件 ----------

async def test_saga_single_compensation_failure_does_not_block_others(wf_env):
    env = wf_env
    ran = []

    async def _step_a(ctx):
        return {"v": 1}

    async def _comp_a(ctx):
        ran.append("a")
        return {"ok": True}

    async def _step_b(ctx):
        return {"v": 2}

    async def _comp_b_fails(ctx):
        raise RuntimeError("refund API down")

    async def _step_c(ctx):
        raise RuntimeError("boom")

    for name, fn in [("wf_a", _step_a), ("wf_comp_a", _comp_a),
                     ("wf_b", _step_b), ("wf_comp_b", _comp_b_fails),
                     ("wf_c", _step_c)]:
        _register_tool(name, fn)
    try:
        wf = await make_workflow(env.factory, "saga-partial-fail", nodes=[
            CFG_ON,
            {"id": "a", "name": "A", "type": "tool", "tool_name": "wf_a",
             "compensation": {"tool": "wf_comp_a"}},
            {"id": "b", "name": "B", "type": "tool", "tool_name": "wf_b",
             "compensation": {"tool": "wf_comp_b"}},
            {"id": "c", "name": "C", "type": "tool", "tool_name": "wf_c"},
        ], edges=[{"from": "a", "to": "b"}, {"from": "b", "to": "c"}])

        outcome, run, nodes = await run_workflow(env, wf)

        assert outcome == "failed"
        saga = run.context.get("__saga_compensation__")
        assert saga["compensated"] == ["a"]
        assert saga["compensation_failed"] == ["b"]
        assert ran == ["a"]  # b 的补偿抛错，但没有阻断 a 的补偿
        events = await _events(env, run.id)
        failed_events = [e for e in events
                         if e.type == "saga.compensation.failed"]
        assert len(failed_events) == 1
        assert failed_events[0].payload["node"] == "b"
    finally:
        for name in ("wf_a", "wf_comp_a", "wf_b", "wf_comp_b", "wf_c"):
            _unregister_tool(name)


# ---------- 4. 默认关闭：行为与现在一致 ----------

async def test_saga_default_off_matches_prior_behavior(wf_env):
    env = wf_env

    async def _ok(ctx):
        return {"ok": True}

    async def _boom(ctx):
        raise RuntimeError("boom")

    _register_tool("wf_ok3", _ok)
    _register_tool("wf_boom3", _boom)
    try:
        # 不带 compensate_on_failure 哨兵节点：等价于存量工作流
        wf = await make_workflow(env.factory, "saga-off", nodes=[
            {"id": "t1", "name": "先行", "type": "tool",
             "tool_name": "wf_ok3",
             "compensation": {"tool": "wf_ok3"}},  # 即使声明了补偿也不触发
            {"id": "t2", "name": "故障", "type": "tool",
             "tool_name": "wf_boom3"},
        ], edges=[{"from": "t1", "to": "t2"}])

        outcome, run, nodes = await run_workflow(env, wf)

        assert outcome == "failed"
        assert run.status == "failed"
        assert nodes["t1"].status == "completed"
        assert nodes["t2"].status == "failed"
        assert "__saga_compensation__" not in (run.context or {})
        events = await _events(env, run.id)
        assert not any(e.type.startswith("saga.") for e in events)
    finally:
        _unregister_tool("wf_ok3")
        _unregister_tool("wf_boom3")


# ---------- 5. 补偿后终态仍是 failed，输出携带清单 ----------

async def test_saga_final_status_stays_failed_with_manifest(wf_env):
    env = wf_env

    async def _ok(ctx):
        return {"ok": True}

    async def _comp_ok(ctx):
        return {"ok": True}

    async def _boom(ctx):
        raise RuntimeError("boom")

    _register_tool("wf_ok4", _ok)
    _register_tool("wf_comp_ok4", _comp_ok)
    _register_tool("wf_boom4", _boom)
    try:
        wf = await make_workflow(env.factory, "saga-manifest", nodes=[
            CFG_ON,
            {"id": "t1", "name": "先行", "type": "tool",
             "tool_name": "wf_ok4",
             "compensation": {"tool": "wf_comp_ok4"}},
            {"id": "t2", "name": "故障", "type": "tool",
             "tool_name": "wf_boom4"},
        ], edges=[{"from": "t1", "to": "t2"}])

        outcome, run, nodes = await run_workflow(env, wf)

        assert outcome == "failed"
        assert run.status == "failed"  # 补偿不是成功，终态不变
        saga = run.context["__saga_compensation__"]
        assert saga["compensated"] == ["t1"]
        assert saga["compensation_failed"] == []
    finally:
        _unregister_tool("wf_ok4")
        _unregister_tool("wf_comp_ok4")
        _unregister_tool("wf_boom4")


# ---------- 6. 只补已成功节点：未执行/失败节点不补 ----------

async def test_saga_only_compensates_completed_nodes(wf_env):
    env = wf_env
    compensated_nodes = []

    async def _ok(ctx):
        return {"ok": True}

    async def _comp(ctx):
        compensated_nodes.append("t1")
        return {"ok": True}

    async def _boom(ctx):
        raise RuntimeError("boom")

    _register_tool("wf_ok5", _ok)
    _register_tool("wf_comp5", _comp)
    _register_tool("wf_boom5", _boom)
    try:
        # t1 成功且声明补偿；t2 失败（自身失败节点不该被补偿）；
        # t3 因 t2 失败被跳过（never-run 节点不该被补偿）。
        wf = await make_workflow(env.factory, "saga-scope", nodes=[
            CFG_ON,
            {"id": "t1", "name": "先行", "type": "tool",
             "tool_name": "wf_ok5", "compensation": {"tool": "wf_comp5"}},
            {"id": "t2", "name": "故障", "type": "tool",
             "tool_name": "wf_boom5",
             "compensation": {"tool": "wf_comp5"}},
            {"id": "t3", "name": "未执行", "type": "tool",
             "tool_name": "wf_ok5", "compensation": {"tool": "wf_comp5"}},
        ], edges=[{"from": "t1", "to": "t2"}, {"from": "t2", "to": "t3"}])

        outcome, run, nodes = await run_workflow(env, wf)

        assert outcome == "failed"
        assert nodes["t1"].status == "completed"
        assert nodes["t2"].status == "failed"
        assert nodes["t3"].status == "skipped"
        saga = run.context["__saga_compensation__"]
        assert saga["compensated"] == ["t1"]  # 只补了 t1
        assert compensated_nodes == ["t1"]
    finally:
        _unregister_tool("wf_ok5")
        _unregister_tool("wf_comp5")
        _unregister_tool("wf_boom5")


# ---------- 7. 校验：compensate_on_failure 必须是布尔值 ----------

def test_compensate_on_failure_must_be_bool():
    graph = WorkflowGraph(
        nodes=[{"compensate_on_failure": "yes"},
              {"id": "a", "name": "A", "type": "tool",
               "tool_name": "any"}],
        edges=[])
    try:
        graph.validate(tools=None)
        assert False, "应拒绝非布尔值"
    except WorkflowValidationError as exc:
        assert "compensate_on_failure" in str(exc)


def test_tool_node_compensation_field_must_have_tool():
    graph = WorkflowGraph(
        nodes=[{"id": "a", "name": "A", "type": "tool", "tool_name": "any",
               "compensation": {"args": {}}}],  # 缺 tool
        edges=[])
    try:
        graph.validate(tools=None)
        assert False, "应拒绝缺 tool 的 compensation"
    except WorkflowValidationError as exc:
        assert "compensation" in str(exc)


def test_default_compensate_on_failure_is_false():
    graph = WorkflowGraph(nodes=[
        {"id": "a", "name": "A", "type": "tool", "tool_name": "any"},
    ], edges=[])
    assert graph.compensate_on_failure is False
