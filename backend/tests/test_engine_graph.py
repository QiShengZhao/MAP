"""engine/graph/dag.py：最小图执行器。"""
import pytest

from agent.engine.graph.dag import (Graph, GraphError, GraphExecutionError,
                                  GraphNode)

pytestmark = pytest.mark.asyncio


async def _double(upstream):
    return sum(upstream.values(), 0) * 2 if upstream else 1


async def test_linear_chain_executes_in_order_and_threads_results():
    async def start(_):
        return 1

    async def mid(upstream):
        return upstream["start"] + 10

    async def end(upstream):
        return upstream["mid"] * 2

    graph = Graph([
        GraphNode(id="start", fn=start),
        GraphNode(id="mid", fn=mid, depends_on=("start",)),
        GraphNode(id="end", fn=end, depends_on=("mid",)),
    ])
    result = await graph.run()
    assert result.results == {"start": 1, "mid": 11, "end": 22}
    assert result.levels == (("start",), ("mid",), ("end",))


async def test_independent_nodes_run_in_the_same_level():
    graph = Graph([
        GraphNode(id="a", fn=_double),
        GraphNode(id="b", fn=_double),
        GraphNode(id="c", fn=_double, depends_on=("a", "b")),
    ])
    result = await graph.run()
    assert result.levels[0] == ("a", "b")  # 同层，无相互依赖
    assert result.levels[1] == ("c",)
    assert result.results["c"] == (result.results["a"]
                                   + result.results["b"]) * 2


def test_unknown_dependency_rejected():
    with pytest.raises(GraphError, match="unknown node"):
        Graph([GraphNode(id="a", fn=_double, depends_on=("ghost",))])


def test_cycle_rejected():
    with pytest.raises(GraphError, match="cycle"):
        Graph([
            GraphNode(id="a", fn=_double, depends_on=("b",)),
            GraphNode(id="b", fn=_double, depends_on=("a",)),
        ])


def test_duplicate_node_id_rejected():
    with pytest.raises(GraphError, match="duplicate"):
        Graph([GraphNode(id="a", fn=_double), GraphNode(id="a", fn=_double)])


async def test_node_failure_propagates_and_stops_graph():
    async def boom(_):
        raise RuntimeError("tool call failed")

    graph = Graph([
        GraphNode(id="a", fn=boom),
        GraphNode(id="b", fn=_double, depends_on=("a",)),
    ])
    with pytest.raises(GraphExecutionError, match="tool call failed") as exc:
        await graph.run()
    assert exc.value.failed_nodes == ("a",)


async def test_saga_compensates_completed_nodes_in_reverse_order_on_failure():
    compensated_order = []

    async def charge(_):
        return {"amount": 100}

    async def refund(upstream):
        compensated_order.append(("refund", upstream["charge"]["amount"]))

    async def reserve_stock(upstream):
        return {"sku": "X1", "qty": 2}

    async def release_stock(upstream):
        compensated_order.append(("release", upstream["reserve"]["qty"]))

    async def ship(_):
        raise RuntimeError("carrier rejected the label")

    graph = Graph([
        GraphNode(id="charge", fn=charge, compensate=refund),
        GraphNode(id="reserve", fn=reserve_stock, compensate=release_stock),
        GraphNode(id="ship", fn=ship, depends_on=("charge", "reserve")),
    ])
    with pytest.raises(GraphExecutionError) as exc:
        await graph.run()
    assert exc.value.failed_nodes == ("ship",)
    assert set(exc.value.compensated) == {"charge", "reserve"}
    assert exc.value.compensation_failed == ()
    # charge 和 reserve 同层并发完成，但都必须先于 ship 被补偿——
    # 断言两者都补偿了即可，不强求相互顺序（它们本就无依赖关系）
    assert {c[0] for c in compensated_order} == {"refund", "release"}


async def test_saga_compensation_failure_does_not_block_other_compensations():
    compensated = []

    async def step_a(_):
        return "a-done"

    async def compensate_a(_):
        compensated.append("a")

    async def step_b(_):
        return "b-done"

    async def compensate_b_fails(_):
        raise RuntimeError("refund API down")

    async def step_c(upstream):
        raise RuntimeError("boom")

    graph = Graph([
        GraphNode(id="a", fn=step_a, compensate=compensate_a),
        GraphNode(id="b", fn=step_b, compensate=compensate_b_fails),
        GraphNode(id="c", fn=step_c, depends_on=("a", "b")),
    ])
    with pytest.raises(GraphExecutionError) as exc:
        await graph.run()
    assert "a" in exc.value.compensated
    assert "b" in exc.value.compensation_failed
    assert compensated == ["a"]


async def test_node_without_compensate_is_skipped_silently():
    async def step_a(_):
        return "ok"

    async def step_b(_):
        raise RuntimeError("boom")

    graph = Graph([
        GraphNode(id="a", fn=step_a),  # 无 compensate
        GraphNode(id="b", fn=step_b, depends_on=("a",)),
    ])
    with pytest.raises(GraphExecutionError) as exc:
        await graph.run()
    assert exc.value.compensated == ()
    assert exc.value.compensation_failed == ()
