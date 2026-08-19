"""最小图执行器（docs/phase2/plan.md §2.2）。

现状：``execution/workflow.py`` 已有工作流定义/校验/触发，但与 agent run
是两套互不相通的执行体系——workflow 节点不能是 agent，agent 的工具不能是
workflow。真正的「图×agent 双向嵌套」「动态图」是批次F 对接 workflow.py
的工作，量级很大，这里不做。Saga 补偿的**判定逻辑**（失败后按什么顺序、
对哪些节点回滚）现在就能独立验证，所以先在这里落地——接线到 workflow.py
时换的是「补偿动作从哪来」，不是这套判定本身。
"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable

from agent.engine.failure.contracts import VersionQuadruple


class GraphError(Exception):
    """图定义非法：依赖指向不存在的节点，或存在环。"""


class GraphExecutionError(GraphError):
    """运行时失败，已尝试对已完成节点执行 Saga 补偿。

    ``compensated``/``compensation_failed`` 让调用方能审计「回滚是否真的
    干净」——补偿本身失败不能被吞掉，那等于制造第二个静默失败。
    """

    def __init__(self, message: str, *, failed_nodes: tuple[str, ...],
                compensated: tuple[str, ...],
                compensation_failed: tuple[str, ...],
                events: tuple[dict[str, Any], ...] = ()):
        super().__init__(message)
        self.failed_nodes = failed_nodes
        self.compensated = compensated
        self.compensation_failed = compensation_failed
        self.events = events


NodeFn = Callable[[dict[str, Any]], Awaitable[Any]]


@dataclass(frozen=True)
class GraphNode:
    """一个节点。``fn`` 收到的入参是上游全部依赖节点结果组成的 dict
    （键为上游节点 id），返回值会被存进本节点的结果，供下游读取。

    ``compensate``（可选）是 Saga 补偿动作：图内任一节点失败时，对**已经
    成功**的节点按完成的逆序依次调用各自的 ``compensate``——这是 Saga 模式
    的核心：没有分布式事务，靠「反向执行已发生的动作」把状态推回去。
    ``compensate`` 收到的入参是该节点自己的 upstream dict **加上**它自己
    的执行结果（键为节点自身 id），因为补偿往往需要知道「当时做了什么」
    才能撤销（如退款需要知道当时扣了多少）。
    """

    id: str
    fn: NodeFn
    depends_on: tuple[str, ...] = ()
    compensate: NodeFn | None = None
    node_type: str = "tool"
    version_quadruple: VersionQuadruple = field(default_factory=VersionQuadruple)


@dataclass(frozen=True)
class GraphRunResult:
    results: dict[str, Any] = field(default_factory=dict)
    levels: tuple[tuple[str, ...], ...] = ()  # 按执行的拓扑层级分组
    events: tuple[dict[str, Any], ...] = ()


class Graph:
    def __init__(self, nodes: list[GraphNode]):
        self._nodes = {n.id: n for n in nodes}
        if len(self._nodes) != len(nodes):
            raise GraphError("duplicate node id in graph definition")
        self._validate()

    def _validate(self) -> None:
        for node in self._nodes.values():
            for dep in node.depends_on:
                if dep not in self._nodes:
                    raise GraphError(
                        f"node {node.id!r} depends on unknown node {dep!r}")
        self.topological_levels()  # 触发环检测（跑不出全部层级即有环）

    def topological_levels(self) -> tuple[tuple[str, ...], ...]:
        """Kahn 算法分层：同一层内节点彼此无依赖，可以并发执行。"""
        remaining = dict(self._nodes)
        done: set[str] = set()
        levels: list[tuple[str, ...]] = []
        while remaining:
            ready = tuple(sorted(
                nid for nid, n in remaining.items()
                if all(dep in done for dep in n.depends_on)))
            if not ready:
                raise GraphError(
                    f"cycle detected among nodes: {sorted(remaining)}")
            levels.append(ready)
            for nid in ready:
                done.add(nid)
                del remaining[nid]
        return tuple(levels)

    async def run(self, initial: dict[str, Any] | None = None
                  ) -> GraphRunResult:
        """按拓扑层级顺序执行；每层内部用 ``asyncio.gather`` 并发跑。

        单个节点失败会中断整张图——图引擎本身不做「跳过失败节点继续」的
        隐式容错（那会把失败悄悄吞掉）。失败时对**已完成**的节点按完成逆序
        执行 Saga 补偿（见 ``GraphNode.compensate``），再抛
        ``GraphExecutionError``；调用方据此知道回滚到了哪一步、有没有
        补偿本身也失败的节点。
        """
        results: dict[str, Any] = dict(initial or {})
        levels = self.topological_levels()
        completed: list[str] = []
        events: list[dict[str, Any]] = []

        for level in levels:

            async def _run_one(node_id: str) -> Any:
                node = self._nodes[node_id]
                upstream = {dep: results[dep] for dep in node.depends_on}
                events.append(self._event(node, "started"))
                return await node.fn(upstream)

            outcomes = await asyncio.gather(
                *(_run_one(nid) for nid in level), return_exceptions=True)
            failed: list[str] = []
            for node_id, outcome in zip(level, outcomes):
                if isinstance(outcome, BaseException):
                    failed.append(node_id)
                else:
                    results[node_id] = outcome
                    completed.append(node_id)
                    events.append(self._event(self._nodes[node_id], "completed"))

            if failed:
                compensated, comp_failed = await self._compensate(
                    completed, results, events)
                raise GraphExecutionError(
                    f"node(s) {failed} failed: {outcomes}",
                    failed_nodes=tuple(failed),
                    compensated=tuple(compensated),
                    compensation_failed=tuple(comp_failed),
                    events=tuple(events))

        return GraphRunResult(results=results, levels=levels,
                              events=tuple(events))

    @staticmethod
    def _event(node: GraphNode, status: str) -> dict[str, Any]:
        v = node.version_quadruple
        return {
            "event_type": f"graph.node.{status}", "node": node.id,
            "node_type": node.node_type,
            "version_quadruple": {
                "prompt_version": v.prompt_version,
                "model_version": v.model_version,
                "playbook_version": v.playbook_version,
                "tool_version": v.tool_version,
            },
        }

    async def _compensate(self, completed: list[str], results: dict[str, Any],
                          events: list[dict[str, Any]] | None = None
                          ) -> tuple[list[str], list[str]]:
        """按完成的逆序补偿——后完成的动作往往依赖先完成的动作的结果，
        撤销顺序必须相反，否则可能对着已经不存在的前置状态做补偿。
        单个节点补偿失败不能中断其余节点的补偿——那会让本可回滚的部分
        也保持在失坏状态，扩大而不是缩小资损面。
        """
        compensated: list[str] = []
        failed: list[str] = []
        for node_id in reversed(completed):
            node = self._nodes[node_id]
            if node.compensate is None:
                continue
            try:
                upstream = {dep: results[dep] for dep in node.depends_on}
                upstream[node_id] = results[node_id]
                await node.compensate(upstream)
                compensated.append(node_id)
                if events is not None:
                    event = self._event(node, "compensated")
                    event["event_type"] = "graph.node.compensated"
                    events.append(event)
            except Exception:  # noqa: BLE001 —— 补偿失败要继续补别的节点
                failed.append(node_id)
                if events is not None:
                    event = self._event(node, "compensation_failed")
                    event["event_type"] = "graph.node.compensation_failed"
                    events.append(event)
        return compensated, failed
