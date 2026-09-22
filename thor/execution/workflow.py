"""Workflow 编排引擎：DAG 解析、分层并行执行、条件分支、上下文传递。

节点类型：
- agent     : 调用租户 AgentDef；prompt 模板可引用上游输出；可注入 Skill
              （业务 SOP）与 MCP 业务工具（mcp.<server>.<tool>）
- tool      : 直接执行内置工具（ToolRegistry）或 MCP 工具；高风险内置工具
              走现有 HITL 审批
- condition : 表达式求值（{{path}} 取值 + 比较/逻辑），输出 {result: bool}

分层语义：入边全部完成即就绪，同一轮就绪节点 asyncio.gather 并行执行。
上下文：context[node_id] = {"status", "output"}；模板 {{nodeId.output.field}} 引用。
检查点：每轮持久化 context，支持崩溃后从已完成节点续跑（resume）。
"""
import asyncio
import ast
import hashlib
import json
import logging
import re
import time
import traceback
from datetime import datetime, timedelta

from sqlalchemy import func, select

from thor_platform.config import settings
from thor.domain.models import (ApprovalRequest, ApprovalStatus, RunEvent,
                               Skill, WorkflowDef, WorkflowNodeRun,
                               WorkflowRun)
from thor.domain.execution_wait_models import ExecutionWait
from thor.engine.loop import critic as loop_critic
from thor.execution.agent_loop_common import (PARALLEL_SAFE_TOOLS,
                                              extract_json_object as
                                              _shared_extract_json_object,
                                              inject_skill_instructions)
from thor.execution.dispatch_outbox import (ExecutionDispatchOutboxRelay,
                                            ExecutionDispatchOutboxService)
from thor.execution.invocations import InvocationService
from thor.execution.runner import RunOutcome, Runner
from thor.execution.waits import ExecutionWaitService
from thor.execution.session_discipline import SessionDiscipline
from thor_platform.db import tenant_session
from thor_platform.redis_client import redis_client
from thor.platform_services.billing import BillingService
from thor.platform_services.policy import PolicyService
from thor.platform_services.usage import UsageMeter
from thor.llm_runtime.approval import ApprovalService
from thor.llm_runtime.guardrails import GuardrailBlocked, Guardrails
from thor.llm_runtime.mcp_client import McpError, call_tool as mcp_call_tool
from thor.llm_runtime.mcp_client import load_tools as load_mcp_tools
from thor.llm_runtime.model_provider import ToolCall
from thor.llm_runtime.model_router import ModelRouter
from thor.runtime.agents import AgentRegistry
from thor.runtime.tools import ToolContext, ToolRegistry
from thor.scheduling.queue import RunQueue  # compatibility patch/test seam

log = logging.getLogger("workflow")

VAR_RE = re.compile(r"\{\{\s*([\w.\-]+)\s*\}\}")


def _extract_json_object(text: str):
    """把 LLM 文本解析为 JSON 对象：整体解析 → ```json 代码块 →
    首尾花括号子串。真实 LLM 常包裹 markdown，需逐级提取。"""
    try:
        parsed = json.loads(text)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass
    m = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text)
    if m:
        try:
            parsed = json.loads(m.group(1))
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    s, e = text.find("{"), text.rfind("}")
    if s != -1 and e > s:
        try:
            parsed = json.loads(text[s:e + 1])
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            pass
    return None

_ARITH_OPS = {ast.Add: lambda a, b: a + b, ast.Sub: lambda a, b: a - b,
              ast.Mult: lambda a, b: a * b, ast.Div: lambda a, b: a / b}
_COMPARE_OPS = {ast.Eq: lambda a, b: a == b, ast.NotEq: lambda a, b: a != b,
                ast.Gt: lambda a, b: a > b, ast.GtE: lambda a, b: a >= b,
                ast.Lt: lambda a, b: a < b, ast.LtE: lambda a, b: a <= b,
                ast.In: lambda a, b: a in b,
                ast.NotIn: lambda a, b: a not in b}


class WorkflowValidationError(ValueError):
    pass


class RunCancelled(Exception):
    pass


class WorkflowNodeWaiting(Exception):
    """Internal control flow: a node has a durable unresolved child wait."""

    def __init__(self, wait_id: str):
        self.wait_id = wait_id
        super().__init__(f"workflow node waiting: {wait_id}")


def _lookup(path: str, ctx: dict):
    """按 {{path}} 从上下文取值；trigger 为初始载荷。"""
    parts = path.split(".")
    node_id = parts[0]
    if node_id == "trigger":
        val = ctx.get("trigger", {})
        for part in parts[1:]:
            val = val.get(part) if isinstance(val, dict) else None
        return val
    node = ctx.get(node_id, {})
    val = node.get("output")
    if val is None:
        return None
    rest = parts[1:]
    if rest and rest[0] == "output":  # {{node.output}} 即整个输出
        rest = rest[1:]
    for part in rest:
        if isinstance(val, dict):
            val = val.get(part)
        elif isinstance(val, list) and part.isdigit() and int(part) < len(val):
            val = val[int(part)]
        else:
            return None
    return val


def base(node_key: str) -> str:
    """循环实例 key(n3@l1:0@l2:2) 还原为基础节点 id(n3)。"""
    return str(node_key).split("@", 1)[0]


def parse_inst_key(key: str):
    """'n3@l1:0@l2:2' -> ('n3', [('l1', 0), ('l2', 2)])（多层嵌套循环路径）。"""
    parts = str(key).split("@")
    nid = parts[0]
    path = []
    for seg in parts[1:]:
        lid, _, rnd = seg.partition(":")
        try:
            path.append((lid, int(rnd)))
        except ValueError:
            continue
    return nid, path


def scope_of_path(path: list) -> str:
    """[(l1,0),(l2,2)] -> '@l1:0@l2:2'（实例作用域前缀）。"""
    return "".join(f"@{lid}:{r}" for lid, r in path)


def parse_scope(scope: str) -> list:
    """'@l1:0@l2:2' -> [(l1,0),(l2,2)]。"""
    return parse_inst_key(f"x{scope}")[1] if scope else []


def scope_of_key(node_key: str) -> str:
    """实例 key 去掉节点 id 后的作用域前缀（'n3@l1:0' -> '@l1:0'）。"""
    return ("@" + str(node_key).split("@", 1)[1]
            if "@" in str(node_key) else "")


def inst_key(node_id: str, path: list) -> str:
    """节点 id + 作用域路径 -> 完整实例 key。"""
    return f"{node_id}{scope_of_path(path)}"


def render_template(text: str, ctx: dict, *, json_mode: bool = False) -> str:
    """把 {{path}} 渲染为上下文值；缺失时保留占位提示。

    json_mode 用于 JSON 上下文（如工具参数）：“{{path}}” 整体替换为
    JSON 字面量——字符串值自动带引号，数值保持数值类型。
    """
    def repl(match):
        val = _lookup(match.group(1), ctx)
        if val is None:
            return f"[missing:{match.group(1)}]"
        if isinstance(val, str) and not json_mode:
            return val
        return json.dumps(val, ensure_ascii=False)

    if json_mode:
        text = re.sub(r'"\{\{\s*([\w.\-]+)\s*\}\}"',
                      lambda m: repl(m), text)
    return VAR_RE.sub(repl, text or "")


def eval_expression(expr: str, ctx: dict) -> bool:
    """安全求值条件表达式：白名单 AST，支持变量/算术/比较/逻辑/成员。"""
    expr = VAR_RE.sub(lambda m: repr(_lookup(m.group(1), ctx)), expr or "")
    try:
        tree = ast.parse(expr, mode="eval")
    except SyntaxError as exc:
        raise WorkflowValidationError(
            f"表达式语法错误: {expr}") from exc

    def walk(node):
        if isinstance(node, ast.Expression):
            return walk(node.body)
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, (ast.List, ast.Tuple)):
            return [walk(e) for e in node.elts]
        if isinstance(node, ast.Name) and node.id in ("True", "False", "None"):
            return {"True": True, "False": False, "None": None}[node.id]
        if isinstance(node, ast.BinOp) and type(node.op) in _ARITH_OPS:
            return _ARITH_OPS[type(node.op)](walk(node.left), walk(node.right))
        if isinstance(node, ast.Compare):
            left = walk(node.left)
            for op, comparator in zip(node.ops, node.comparators):
                right = walk(comparator)
                if type(op) not in _COMPARE_OPS:
                    raise WorkflowValidationError(
                        f"不支持的比较运算: {type(op).__name__}")
                if not _COMPARE_OPS[type(op)](left, right):
                    return False
                left = right
            return True
        if isinstance(node, ast.BoolOp) and \
                isinstance(node.op, (ast.And, ast.Or)):
            values = [walk(v) for v in node.values]
            return all(values) if isinstance(node.op, ast.And) else any(values)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return not walk(node.operand)
        raise WorkflowValidationError(
            f"表达式包含不支持的语法: {type(node).__name__}")

    return bool(walk(tree))


class WorkflowGraph:
    """节点/边集合的图结构：拓扑就绪判定 + 环检测。

    节点类型：
    - agent / tool / condition : 基础节点
    - loop                  : 循环（对 items 逐项执行循环体，全图统一
                              调度，支持嵌套/条件分支/join）
    - map                   : 批次 F 新增——对 items 列表做有界并发扇出
                              （见 WorkflowEngine._run_map 文档字符串）
    - join                  : 聚合（收集循环/多分支输出）
    - approval              : 人工审批（等待 approve/reject）
    边可带 when(true/false) 或 on_error(true，失败容错分支)。
    """

    NODE_TYPES = ("agent", "tool", "condition", "loop", "join",
                  "approval", "workflow", "map")
    # map 节点 body 允许的子节点类型：map 不接入主调度器（_ready/
    # _advance_loops/_join），body 节点由 WorkflowEngine._run_map 直接
    # 调用 _execute_node 执行，因此不支持依赖主调度器状态的节点类型
    # （loop/join/approval/workflow/嵌套 map）——诚实缩小范围，见该方法
    # 文档字符串。
    MAP_BODY_TYPES = ("agent", "tool", "condition")

    def __init__(self, nodes: list, edges: list):
        nodes = nodes or []
        self.node_defs = {str(n["id"]): n for n in nodes if n.get("id")}
        self.edges = edges or []
        self.out_edges: dict[str, list] = {}
        self.in_edges: dict[str, list] = {}
        for edge in self.edges:
            src, dst = str(edge.get("from", "")), str(edge.get("to", ""))
            self.out_edges.setdefault(src, []).append(edge)
            self.in_edges.setdefault(dst, []).append(edge)
        # 工作流级配置（如 compensate_on_failure）：没有专门的 DB 列承载，
        # 复用既有 nodes JSON 列，以“无 id”的哨兵条目携带——node_defs 的
        # 构建本就按惯例过滤掉无 id 的条目（见上），零侵入、旧工作流不受影响。
        self._config = next(
            (n for n in nodes
             if not n.get("id") and "compensate_on_failure" in n), {})

    @property
    def compensate_on_failure(self) -> bool:
        """Saga 补偿开关：默认 False，存量工作流行为零变化（批次 F）。"""
        return bool(self._config.get("compensate_on_failure", False))

    def validate(self, agents: set | None = None,
                 tools: set | None = None) -> None:
        if not self.node_defs:
            raise WorkflowValidationError("编排至少需要一个节点")
        raw_flag = self._config.get("compensate_on_failure")
        if raw_flag is not None and not isinstance(raw_flag, bool):
            raise WorkflowValidationError(
                "compensate_on_failure 必须是布尔值")
        for node in self.node_defs.values():
            ntype = node.get("type")
            if ntype not in self.NODE_TYPES:
                raise WorkflowValidationError(
                    f"节点 {node.get('name')} 类型 无效: {ntype}")
            if ntype == "agent":
                if agents is not None and \
                        node.get("agent_name") not in agents:
                    raise WorkflowValidationError(
                        f"agent 节点 {node.get('name')} 引用的 Agent "
                        f"不存在: {node.get('agent_name')}")
            elif ntype == "tool":
                tool_name = str(node.get("tool_name", ""))
                if tools is not None and not tool_name.startswith("mcp.") \
                        and tool_name not in tools:
                    raise WorkflowValidationError(
                        f"tool 节点 {node.get('name')} 引用的工具不存在: "
                        f"{tool_name}")
                comp = node.get("compensation")
                if comp is not None and (
                        not isinstance(comp, dict) or
                        not str(comp.get("tool") or "")):
                    raise WorkflowValidationError(
                        f"tool 节点 {node.get('name')} 的 compensation "
                        f"字段必须是 {{tool, args}} 且 tool 非空")
            elif ntype == "condition":
                if not node.get("expression"):
                    raise WorkflowValidationError(
                        f"condition 节点 {node.get('name')} 缺少表达式")
            elif ntype == "loop":
                if not node.get("items"):
                    raise WorkflowValidationError(
                        f"loop 节点 {node.get('name')} 缺少 items 表达式")
                mode = str(node.get("mode") or "serial")
                if mode not in ("serial", "parallel"):
                    raise WorkflowValidationError(
                        f"loop 节点 {node.get('name')} 的 mode 必须是 "
                        f"serial/parallel: {mode}")
                try:
                    if int(node.get("timeout_sec") or 0) < 0:
                        raise ValueError
                except ValueError:
                    raise WorkflowValidationError(
                        f"loop 节点 {node.get('name')} 的 timeout_sec 不能为负") \
                        from None
            elif ntype == "join":
                source = node.get("source")
                if source:
                    src_def = self.node_defs.get(source)
                    if not src_def or src_def.get("type") != "loop":
                        raise WorkflowValidationError(
                            f"join 节点 {node.get('name')} 的 source "
                            f"必须是 loop 节点: {source}")
                    body = self.loop_body(source, str(node.get("id")))
                    if not body:
                        raise WorkflowValidationError(
                            f"loop {source} 与 join {node.get('id')} "
                            f"之间的循环体为空")
                agg = str(node.get("aggregate") or "list")
                if agg not in ("list", "sum", "avg", "concat"):
                    raise WorkflowValidationError(
                        f"join 节点 {node.get('name')} 的 aggregate 必须是 "
                        f"list/sum/avg/concat: {agg}")
            elif ntype == "approval":
                try:
                    if int(node.get("timeout_sec") or 3600) <= 0:
                        raise ValueError
                except ValueError:
                    raise WorkflowValidationError(
                        f"approval 节点 {node.get('name')} 的 timeout_sec "
                        f"必须为正数") from None
            elif ntype == "map":
                map_nid = str(node.get("id"))
                if self._in_any_loop_body(map_nid):
                    raise WorkflowValidationError(
                        f"map 节点 {node.get('name')} 不能位于任何 loop "
                        f"的循环体内（本波不支持 map 嵌套在 loop 内）")
                if not node.get("items"):
                    raise WorkflowValidationError(
                        f"map 节点 {node.get('name')} 缺少 items 表达式")
                body = node.get("body") or []
                if not isinstance(body, list) or not body:
                    raise WorkflowValidationError(
                        f"map 节点 {node.get('name')} 的 body 必须是非空"
                        f"节点 id 列表")
                for bid in body:
                    bid = str(bid)
                    if bid == map_nid:
                        raise WorkflowValidationError(
                            f"map 节点 {node.get('name')} 的 body 不能包含"
                            f"自身")
                    bdef = self.node_defs.get(bid)
                    if not bdef:
                        raise WorkflowValidationError(
                            f"map 节点 {node.get('name')} 的 body 引用不"
                            f"存在的节点: {bid}")
                    if bdef.get("type") not in self.MAP_BODY_TYPES:
                        raise WorkflowValidationError(
                            f"map 节点 {node.get('name')} 的 body 节点 "
                            f"{bid} 类型必须是 "
                            f"{'/'.join(self.MAP_BODY_TYPES)}"
                            f"（本波不支持 body 内嵌 loop/join/approval/"
                            f"workflow/map）")
                    if self.in_edges.get(bid) or self.out_edges.get(bid):
                        raise WorkflowValidationError(
                            f"map 节点 {node.get('name')} 的 body 节点 "
                            f"{bid} 不能被图中的边引用——map 的 body 是私有"
                            f"子图，只能由 map 节点自身管理")
                try:
                    max_conc = int(node.get("max_concurrency") or 5)
                except (TypeError, ValueError):
                    raise WorkflowValidationError(
                        f"map 节点 {node.get('name')} 的 max_concurrency "
                        f"必须是整数") from None
                if not (1 <= max_conc <= 20):
                    raise WorkflowValidationError(
                        f"map 节点 {node.get('name')} 的 max_concurrency "
                        f"必须在 1~20 之间")
                reduce_mode = str(node.get("reduce") or "collect")
                if reduce_mode not in ("collect", "sum", "avg", "concat"):
                    raise WorkflowValidationError(
                        f"map 节点 {node.get('name')} 的 reduce 必须是 "
                        f"collect/sum/avg/concat: {reduce_mode}")
                coe = node.get("continue_on_error")
                if coe is not None and not isinstance(coe, bool):
                    raise WorkflowValidationError(
                        f"map 节点 {node.get('name')} 的 continue_on_error "
                        f"必须是布尔值")
        # map body 节点是私有子图：不允许与循环体或其它 map body 重叠
        # 占用（map 不支持嵌套，规则比 loop 简单得多，单独校验）
        map_bodies = self.map_bodies()
        if map_bodies:
            loop_owned = {bid for body in self.loop_bodies().values()
                         for bid in body}
            seen: dict[str, str] = {}
            for owner, body in map_bodies.items():
                for bid in body:
                    if bid in loop_owned:
                        raise WorkflowValidationError(
                            f"map 节点 {owner} 的 body 节点 {bid} 已属于"
                            f"某个 loop 的循环体，不能复用")
                    if bid in seen and seen[bid] != owner:
                        raise WorkflowValidationError(
                            f"节点 {bid} 同时属于多个 map 的 body: "
                            f"{seen[bid]}, {owner}")
                    seen[bid] = owner
        # 节点不允许同时属于多个平级循环体（嵌套除外）
        for nid, node in self.node_defs.items():
            owners = [lid for lid, body in self.loop_bodies().items()
                      if nid in body and nid != lid]
            if len(owners) > 1:
                # 仅当 owners 互为嵌套（某 loop 在另一 body 中）时允许
                nested = False
                for a in owners:
                    for b in owners:
                        if a != b and a in self.loop_bodies().get(b, []):
                            nested = True
                if not nested:
                    raise WorkflowValidationError(
                        f"节点 {node.get('name')} 同时属于多个平级循环体: "
                        f"{owners}")
        for edge in self.edges:
            src, dst = str(edge.get("from", "")), str(edge.get("to", ""))
            if src not in self.node_defs or dst not in self.node_defs:
                raise WorkflowValidationError(
                    f"边引用不存在的节点: {src} -> {dst}")
            if src == dst:
                raise WorkflowValidationError("不允许自环")
            if self.node_defs[src].get("type") == "condition" and \
                    edge.get("when") not in ("true", "false") and \
                    self.node_defs[dst].get("type") != "join":
                raise WorkflowValidationError(
                    f"condition 节点 {self.node_defs[src].get('name')} 的"
                    f"下游边必须声明 when(true/false)")
            if edge.get("on_error"):
                if edge.get("when"):
                    raise WorkflowValidationError(
                        "on_error 边不能同时声明 when")
                if self._in_any_loop_body(src) or \
                        self._in_any_loop_body(dst):
                    raise WorkflowValidationError(
                        "循环体内节点暂不支持 on_error 边")
        if self._has_cycle():
            raise WorkflowValidationError("编排存在循环依赖")

    # ---------- 循环体结构 ----------
    def loop_body(self, loop_id: str, join_id: str) -> list[str]:
        """loop 下游可达 ∩ join 上游可达（排除更深层循环体的节点）。

        嵌套循环支持：外层循环体保留内层 loop/join 节点本身，
        但内层循环体的普通节点不在此层展开（由内层实例空间调度）。
        """
        downstream = self._reachable(loop_id)
        upstream = self._ancestors(join_id)
        body = [nid for nid in downstream if nid in upstream
                and nid != loop_id and nid != join_id]
        # 递归排除更深层循环体节点（嵌套循环）
        for lid2, node2 in self.node_defs.items():
            if node2.get("type") != "loop" or lid2 == loop_id \
                    or lid2 not in downstream:
                continue
            for jid, jnode in self.node_defs.items():
                if jnode.get("type") == "join" \
                        and jnode.get("source") == lid2 \
                        and jid in upstream and jid != join_id:
                    for bid in self.loop_body(lid2, jid):
                        if bid in body and bid != lid2:
                            body.remove(bid)
        # 保持拓扑稳定序：按节点定义顺序
        return [nid for nid in self.node_defs if nid in body]

    def loop_bodies(self) -> dict[str, list[str]]:
        """全部 loop 的循环体：{loop_id: [节点id...]}（基于 join.source）。"""
        bodies = {}
        for nid, node in self.node_defs.items():
            if node.get("type") == "join" and node.get("source"):
                bodies.setdefault(str(node["source"]), [])
                for bid in self.loop_body(str(node["source"]), nid):
                    if bid not in bodies[str(node["source"])]:
                        bodies[str(node["source"])].append(bid)
        return bodies

    def map_bodies(self) -> dict[str, list[str]]:
        """全部 map 节点声明的私有 body：{map_id: [子节点id...]}。

        与 loop_body() 不同——不是从图边推导，而是节点定义里显式声明的
        `body` 字段（map 不接入主调度器，见 WorkflowEngine._run_map）。
        """
        return {nid: [str(b) for b in (node.get("body") or [])]
                for nid, node in self.node_defs.items()
                if node.get("type") == "map"}

    def _in_any_loop_body(self, nid: str) -> bool:
        return any(nid in body for body in self.loop_bodies().values())

    def _reachable(self, start: str) -> set[str]:
        seen, stack = set(), [start]
        while stack:
            cur = stack.pop()
            for edge in self.out_edges.get(cur, []):
                if edge["to"] not in seen:
                    seen.add(edge["to"])
                    stack.append(edge["to"])
        return seen

    def _ancestors(self, end: str) -> set[str]:
        seen, stack = set(), [end]
        while stack:
            cur = stack.pop()
            for edge in self.in_edges.get(cur, []):
                if edge["from"] not in seen:
                    seen.add(edge["from"])
                    stack.append(edge["from"])
        return seen

    def _has_cycle(self) -> bool:
        indegree = {nid: len(self.in_edges.get(nid, []))
                    for nid in self.node_defs}
        queue = [nid for nid, degree in indegree.items() if degree == 0]
        seen = 0
        while queue:
            nid = queue.pop()
            seen += 1
            for edge in self.out_edges.get(nid, []):
                indegree[edge["to"]] -= 1
                if indegree[edge["to"]] == 0:
                    queue.append(edge["to"])
        return seen != len(self.node_defs)

    def ready_nodes(self, ctx: dict) -> list[str]:
        """返回所有入边已完成、when 条件满足且未执行的节点 id。"""
        ready = []
        for nid in self.node_defs:
            status = ctx.get(nid, {}).get("status")
            if status in ("completed", "running"):
                continue
            edges_in = self.in_edges.get(nid, [])
            if not edges_in:
                ready.append(nid)
                continue
            ok = True
            for edge in edges_in:
                src = ctx.get(edge["from"], {})
                if src.get("status") != "completed":
                    ok = False
                    break
                when = edge.get("when")
                if when is not None:
                    value = src.get("output", {})
                    result = value.get("result") \
                        if isinstance(value, dict) else value
                    if str(bool(result)).lower() != str(when).lower():
                        ok = False
                        break
            if ok:
                ready.append(nid)
        return ready


class WorkflowEngine:
    # 子流程嵌套深度上限（防 workflow 节点运行期成环/过深）
    MAX_WORKFLOW_DEPTH = 8

    def __init__(self, tenant_id: str, run_id: str):
        self.tenant_id = tenant_id
        self.run_id = run_id
        self.seq = 0
        self._tool_results: dict[str, str] = {}
        self._pending_approval = None
        # 循环展开状态（实例 key = f"{node_id}{scope}"，scope 形如
        # "@l1:0@l2:2" 支持嵌套；顶层 scope 为空串）
        self._loop_bodies: dict[str, list[str]] = {}
        # (loop_id, scope) -> {"total", "items", "rounds",
        #                      "mode", "timeout", "started_at"}
        self._loop_state: dict[tuple[str, str], dict] = {}
        # gather 并行节点共享同一 AsyncSession：串行化所有 flush/commit
        self._db_lock = asyncio.Lock()
        # Saga 补偿的逆序依据：节点真正完成的先后顺序（比 finished_at
        # 时间戳排序更可靠——同一批 gather 内时钟分辨率可能不够）；
        # resume 时用已持久化行的 finished_at 兜底重建
        self._completed_order: list[str] = []
        # 批次F wave-7 任务Q 子任务2：map 子节点补偿账本。
        # _map_child_rows：child_key(`child#map:idx`) -> WorkflowNodeRun
        # 行对象，_get_or_create_map_child_row 是唯一写入口（新建/复用都
        # 登记），供 _run_saga_compensation 判定该实例是否真的 completed
        # ——主调度的 `rows` 字典只含顶层节点，查不到 map 子实例，需要这
        # 张单独的表。resume 时从持久化行统一重建（见 _run_graph）。
        self._map_child_rows: dict = {}
        # _map_completed_ctx：child_key -> 该子节点实例完成那一刻用于渲染
        # 的上下文（即 _run_map 里的 elem_ctx，含 map 自身 item/index 与
        # 同一元素内先跑完的兄弟 body 节点输出）——补偿时的 compensation
        # args 模板必须按"当时"的上下文渲染，不能用触发 Saga 时刻的外层
        # ctx（那里没有 item/index 这些 map 内部细节）。resume 时从持久化
        # 的 row.input["ctx"]（_execute_node 执行时已经落库的同一份渲染
        # 上下文）重建，不额外加字段、不需要数据库迁移。
        self._map_completed_ctx: dict = {}
        # Explicit saga ledger for audit/replay.  The existing compensated /
        # failed arrays remain for compatibility; this records node type and
        # concrete result for agent-node drills as well.
        self._saga_ledger: list[dict] = []

    @staticmethod
    def _new_loop_state() -> dict:
        return {"total": 0, "items": [], "rounds": 0,
                "mode": "serial", "timeout": 0, "started_at": None}

    @staticmethod
    def _inst_key(node_id: str, path: list) -> str:
        return inst_key(node_id, path)

    # ---------- 对外入口 ----------
    @classmethod
    async def start(cls, db, *, tenant_id: str, workflow: WorkflowDef,
                    trigger: str = "manual", payload: dict | None = None,
                    requested_by: str = "", parent_run_id: str | None = None,
                    parent_node_id: str | None = None,
                    depth: int = 0,
                    parent_invocation_id: str | None = None,
                    parent_execution_kind: str | None = None,
                    parent_execution_id: str | None = None,
                    invocation_callsite_id: str = "",
                    invocation_iteration_path: str = "",
                    durable_wait: bool = False,
                    wait_deadline_at: datetime | None = None) -> WorkflowRun:
        """创建运行实例与节点记录，入队由 worker 异步执行。

        parent_run_id/parent_node_id 记录子流程调用链；depth 写入
        context 用于嵌套深度限制（防运行期成环/过深）。
        """
        parent_values = (
            parent_invocation_id,
            parent_execution_kind,
            parent_execution_id,
        )
        has_parent_invocation = any(value is not None for value in parent_values)
        if has_parent_invocation and not all(
                str(value or "").strip() for value in parent_values):
            raise WorkflowValidationError(
                "parent invocation contract requires id, execution kind, "
                "and execution id")
        if workflow.tenant_id != tenant_id:
            raise WorkflowValidationError(
                "workflow tenant does not match invocation tenant")
        run = WorkflowRun(
            tenant_id=tenant_id, workflow_id=workflow.id, status="queued",
            trigger=trigger, trigger_payload=payload or {},
            requested_by=requested_by, parent_run_id=parent_run_id,
            parent_node_id=parent_node_id,
            context={"__wf_depth": depth})
        db.add(run)
        await db.flush()
        definition = {
            "id": workflow.id,
            "name": workflow.name,
            "description": workflow.description,
            "nodes": workflow.nodes or [],
            "edges": workflow.edges or [],
            "enabled": workflow.enabled,
            "on_complete": workflow.on_complete or [],
        }
        definition_digest = hashlib.sha256(
            json.dumps(definition, ensure_ascii=False, sort_keys=True,
                       separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        if has_parent_invocation:
            invocation = await InvocationService.create_child(
                db,
                parent_invocation_id=str(parent_invocation_id),
                tenant_id=tenant_id,
                parent_execution_kind=str(parent_execution_kind),
                parent_execution_id=str(parent_execution_id),
                execution_kind="workflow_run",
                execution_id=run.id,
                target_kind="workflow",
                target_id=workflow.id,
                target_version="legacy:unversioned",
                definition_digest=f"sha256:{definition_digest}",
                callsite_id=invocation_callsite_id,
                iteration_path=invocation_iteration_path,
            )
        else:
            invocation = await InvocationService.create_root(
                db,
                tenant_id=tenant_id,
                execution_kind="workflow_run",
                execution_id=run.id,
                application_id="",
                environment=settings.ENV,
                task_revision=0,
                target_kind="workflow",
                target_id=workflow.id,
                target_version="legacy:unversioned",
                definition_digest=f"sha256:{definition_digest}",
                callsite_id=invocation_callsite_id or f"workflow:{trigger}",
                iteration_path=invocation_iteration_path,
            )
        run.invocation_id = invocation.id
        for node in workflow.nodes or []:
            db.add(WorkflowNodeRun(
                tenant_id=tenant_id, run_id=run.id,
                workflow_id=workflow.id,
                node_id=str(node.get("id", "")),
                node_name=str(node.get("name", "")),
                node_type=str(node.get("type", "agent"))))
        await ExecutionDispatchOutboxService.enqueue_workflow(
            db, run=run, invocation=invocation)
        if durable_wait:
            if (parent_execution_kind != "workflow_run"
                    or str(parent_execution_id or "") != str(parent_run_id or "")
                    or not parent_node_id):
                raise WorkflowValidationError(
                    "durable workflow wait requires exact parent run and node")
            parent = await db.get(WorkflowRun, str(parent_execution_id))
            if not parent:
                raise WorkflowValidationError(
                    "durable workflow wait parent run is missing")
            await ExecutionWaitService.create_workflow_wait(
                db, parent_run=parent, parent_node_id=str(parent_node_id),
                child_run=run, child_invocation=invocation,
                deadline_at=wait_deadline_at)
        await db.flush()
        await db.commit()  # execution identity and dispatch intent are atomic
        try:
            await ExecutionDispatchOutboxRelay.dispatch_due(
                limit=1, execution_id=run.id)
        except Exception:
            # The committed pending intent is the recovery contract.  Keep
            # startup available even when the best-effort low-latency relay
            # cannot claim its own database session.
            log.warning("workflow dispatch relay unavailable for %s", run.id)
        return run

    async def execute(self, *, resume: bool = False,
                      dispatch_generation: int = 0,
                      manual_resume: bool = False) -> str:
        outcome = "failed"
        try:
            async with tenant_session(self.tenant_id) as db:
                run = await db.get(WorkflowRun, self.run_id)
                if not run:
                    return "failed"
                generation = int(dispatch_generation or 0)
                if generation < 0 or manual_resume and (
                        not resume or generation != 0):
                    return RunOutcome.STALE
                if resume:
                    if generation > 0:
                        if (manual_resume
                                or run.status != "waiting_children"
                                or generation != int(
                                    run.dispatch_generation or 0)):
                            return RunOutcome.STALE
                    elif not manual_resume or run.status != "queued":
                        return RunOutcome.STALE
                elif generation > 0:
                    return RunOutcome.STALE
                if run.status == "waiting_children" and not resume:
                    return RunOutcome.WAITING
                if run.status in ("completed", "failed", "cancelled"):
                    return run.status
                run.status = "running"
                run.started_at = run.started_at or datetime.utcnow()
                run.error = ""
                self.seq = int(await db.scalar(select(
                    func.max(RunEvent.seq)).where(
                        RunEvent.run_id == self.run_id)) or 0)
                await db.commit()
                outcome = await self._run_graph(db, run, resume=resume)
        except Exception:
            log.exception("workflow %s crashed", self.run_id)
            outcome = "failed"
            try:
                async with tenant_session(self.tenant_id) as db:
                    run = await db.get(WorkflowRun, self.run_id)
                    if run and run.status not in ("completed", "cancelled"):
                        run.status = "failed"
                        run.error = "engine crash"
                        run.finished_at = datetime.utcnow()
                        await ExecutionWaitService.settle_workflow_child(
                            db, child_run=run)
                        await db.commit()
            except Exception:  # noqa: BLE001
                pass
        return outcome

    # ---------- 图执行 ----------
    async def _run_graph(self, db, run: WorkflowRun, *, resume=False) -> str:
        workflow = await db.get(WorkflowDef, run.workflow_id)
        if not workflow or not workflow.enabled:
            run.status, run.error = "failed", "workflow missing or disabled"
            run.finished_at = datetime.utcnow()
            await ExecutionWaitService.settle_workflow_child(
                db, child_run=run)
            await db.commit()
            return "failed"
        graph = WorkflowGraph(workflow.nodes or [], workflow.edges or [])
        self._graph = graph
        self._workflow_id = workflow.id
        # A resumed execution must not carry a prior failure's compensation
        # records into the new run attempt.
        self._saga_ledger = []
        policy = await PolicyService.get(db, self.tenant_id)
        usage = UsageMeter(self.tenant_id, "", self.run_id)
        tools = ToolRegistry.for_tenant(policy)
        agents = await AgentRegistry.load(db, self.tenant_id)
        graph.validate(agents={a.name for a in agents.agents.values()},
                       tools=set(tools.tools))
        mcp_tools = await load_mcp_tools(db, self.tenant_id)

        rows = {row.node_id: row for row in (await db.execute(
            select(WorkflowNodeRun).where(
                WorkflowNodeRun.run_id == self.run_id))).scalars()}
        ctx = dict(run.context or {})
        ctx.setdefault("trigger", run.trigger_payload or {})
        for nid, row in rows.items():
            if row.status == "completed" and row.output:
                ctx[nid] = {"status": "completed", "output": row.output}
            else:
                ctx.setdefault(nid, {"status": "pending"})
        self._loop_bodies = graph.loop_bodies()
        # map 的私有 body 复用 self._loop_bodies 做“in_body”排除——
        # _ready()/missing 完整性检查都通过 self._loop_bodies 判断某节点
        # 是否由容器节点私有管理、不该出现在主调度的原始节点空间；map 不
        # 往 self._loop_state 注册任何 key，因此循环实例空间调度
        # （_advance_loops/_ready 的“循环实例空间”分支）不会误把 map
        # body 当成循环轮次去调度，两套机制互不干扰。
        self._loop_bodies.update(graph.map_bodies())
        self._init_loop_state(graph, rows)
        # resume：已持久化的完成节点按 finished_at 重建顺序兜底
        # （本次新完成的节点由 _execute_node 按真实完成顺序追加）
        self._completed_order = [
            nid for nid, row in sorted(
                rows.items(),
                key=lambda kv: kv[1].finished_at or datetime.min)
            if row.status == "completed"]
        # map 子节点补偿账本重建（resume 场景，见 __init__ 里
        # _map_child_rows/_map_completed_ctx 的说明）：上面的 `rows` 查询
        # 是 `WHERE run_id = self.run_id` 全量拉取，没有按 node_id 形状过
        # 滤，所以本来就已经含着历史进程创建的 map 子实例行（node_id 形如
        # "child#map:idx"，见 _map_inst_key）——用 "#" 且不含 "@" 识别出
        # 这些行（"@" 是 loop 实例的分隔符，map 不支持嵌套在 loop 内，两
        # 种格式不会同时出现，校验已保证）。ctx 从 row.input["ctx"] 还原
        # ——那是 _execute_node 执行这个子节点时落库的同一份 elem_ctx，
        # 与本次新鲜完成时缓存的内容逐字节等价。
        self._map_child_rows = {
            nid: row for nid, row in rows.items()
            if "#" in nid and "@" not in nid}
        self._map_completed_ctx = {
            nid: dict((row.input or {}).get("ctx") or {})
            for nid, row in self._map_child_rows.items()
            if row.status == "completed"}
        await self._emit(db, "workflow.started",
                         {"workflow_id": workflow.id, "resume": resume})
        try:
            while True:
                await self._check_cancel()
                self._propagate_skips(graph, ctx, rows)
                self._advance_loops(graph, ctx, rows, db)
                self._propagate_skips(graph, ctx, rows)
                ready = self._ready(graph, ctx, rows)
                if not ready:
                    break
                await self._persist(db, run, ctx)
                results = await asyncio.gather(*[
                    self._execute_node(db, run, workflow,
                                       graph.node_defs[base(nid)], ctx,
                                       rows.get(nid), agents, tools, policy,
                                       usage, mcp_tools, nid)
                    for nid in ready
                ], return_exceptions=True)
                waiting: list[WorkflowNodeWaiting] = []
                failed = False
                for nid, result in zip(ready, results):
                    if isinstance(result, WorkflowNodeWaiting):
                        waiting.append(result)
                        ctx[nid] = {"status": "waiting"}
                    elif isinstance(result, Exception):
                        failed = True
                        log.warning("workflow %s node %s failed: %s\n%s",
                                    self.run_id, nid, result,
                                    "".join(traceback.format_exception(result)) if isinstance(result, Exception) else "")
                    else:
                        ctx[nid] = {"status": "completed",
                                    "output": rows[nid].output}
                if failed:
                    if not await self._handle_failure(
                            db, run, graph, ctx, rows, ready, results,
                            usage, tools=tools, policy=policy,
                            mcp_tools=mcp_tools):
                        await usage.flush(db)
                        return "failed"
                if waiting:
                    generation = await \
                        ExecutionWaitService.suspend_workflow_parent(
                            db, parent_run=run,
                            wait_ids=[item.wait_id for item in waiting])
                    await self._emit(db, "workflow.waiting_children", {
                        "wait_ids": [item.wait_id for item in waiting],
                        "dispatch_generation": generation,
                    })
                    await usage.flush(db)
                    await self._persist(db, run, ctx)
                    return RunOutcome.WAITING
            in_body = {nid for body in self._loop_bodies.values()
                       for nid in body}
            missing = [nid for nid in graph.node_defs
                       if nid not in in_body and
                       ctx.get(nid, {}).get("status") not in
                       ("completed", "skipped", "failed")]
            if missing:
                run.status, run.error = "failed", "graph not fully executed"
                run.finished_at = datetime.utcnow()
                await self._emit(db, "workflow.failed",
                                 {"error": run.error})
                await self._persist(db, run, ctx)
                await usage.flush(db)
                return "failed"
            run.status = "completed"
            run.finished_at = datetime.utcnow()
            await self._emit(db, "workflow.completed", {})
            await self._persist(db, run, ctx)
            await self._trigger_on_complete(db, run, workflow, ctx)
            await usage.flush(db)
            return "completed"
        except RunCancelled:
            run.status = "cancelled"
            run.finished_at = datetime.utcnow()
            for row in rows.values():
                if row.status == "running":
                    row.status = "skipped"
            await self._emit(db, "workflow.cancelled", {})
            await self._persist(db, run, ctx)
            return "cancelled"

    # ---------- 循环 / join / 容错调度 ----------
    def _init_loop_state(self, graph: WorkflowGraph, rows: dict) -> None:
        """从已持久化的节点记录恢复循环状态（支持 resume 与嵌套循环）。"""
        for key, row in rows.items():
            nid, path = parse_inst_key(key)
            if not path:
                continue
            # 每层路径段都推进对应 (loop, scope) 的已启动轮数
            for i, (lid, rnd) in enumerate(path):
                scope = scope_of_path(path[:i])
                st = self._loop_state.setdefault(
                    (lid, scope), self._new_loop_state())
                st["rounds"] = max(st["rounds"], rnd + 1)
            # loop 节点实例 completed -> 恢复 total/items/mode/timeout
            if graph.node_defs.get(nid, {}).get("type") == "loop" \
                    and row.status == "completed" \
                    and isinstance(row.output, dict):
                scope = scope_of_path(path[:-1])
                st = self._loop_state.setdefault(
                    (nid, scope), self._new_loop_state())
                st["total"] = int(row.output.get("count") or 0)
                st["items"] = list(row.output.get("items") or [])
                st["mode"] = str(row.output.get("mode") or st["mode"])
                st["timeout"] = int(row.output.get("timeout_sec")
                                     or st["timeout"])
                st["started_at"] = time.monotonic()

    def _advance_loops(self, graph, ctx, rows, db) -> None:
        """推进循环：serial 串行迭代（上一轮终局后启动下一轮），
        parallel 一次性展开全部轮次并行执行；支持嵌套循环作用域。"""
        for (loop_id, scope), st in list(self._loop_state.items()):
            body = self._loop_bodies.get(loop_id, [])
            total = st.get("total", 0)
            if total <= 0:
                continue
            loop_key = f"{loop_id}{scope}"
            row = rows.get(loop_key)
            if row and row.status == "completed":
                out = row.output or {}
                st["total"] = int(out.get("count") or 0)
                st["mode"] = str(out.get("mode") or st["mode"])
                st["timeout"] = int(out.get("timeout_sec")
                                     or st["timeout"])
                total = st["total"]
            elif row and row.status != "completed":
                continue  # loop 节点自身还没完成求值
            # 超时中断：不再启动新轮，未启动轮次标记 skipped
            if st.get("timeout", 0) > 0 and st.get("started_at") \
                    and time.monotonic() - st["started_at"] > st["timeout"]:
                self._interrupt_loop(graph, ctx, rows, loop_id, scope, st)
                continue
            started = st.get("rounds", 0)
            parallel = st.get("mode") == "parallel"
            while started < total:
                if not parallel and started > 0 and not self._round_terminal(
                        graph, loop_id, body, started - 1, scope, ctx):
                    break
                self._start_round(graph, loop_id, body, started, scope,
                                  ctx, rows, db)
                started += 1
            st["rounds"] = started

    def _interrupt_loop(self, graph, ctx, rows, loop_id, scope, st) -> None:
        """循环超时：截断 total 为已启动轮数，未启动轮次标记 skipped。"""
        path = parse_scope(scope)
        for round_i in range(st.get("rounds", 0), st.get("total", 0)):
            for nid in self._loop_bodies.get(loop_id, []):
                key = inst_key(nid, path + [(loop_id, round_i)])
                ctx[key] = {"status": "skipped"}
                if key in rows and rows[key]:
                    rows[key].status = "skipped"
        st["total"] = st.get("rounds", 0)

    def _start_round(self, graph, loop_id, body, round_i, scope, ctx,
                     rows, db) -> None:
        """启动一轮：创建循环体节点实例记录 + 绑定迭代上下文。"""
        st = self._loop_state.get((loop_id, scope)) or self._new_loop_state()
        items = st.get("items", [])
        item = items[round_i] if round_i < len(items) else None
        loop_key = f"{loop_id}{scope}"
        ctx[loop_key] = {"status": "completed", "output": {
            "item": item, "index": round_i,
            "count": st.get("total", 0), "scope": scope}}
        path = parse_scope(scope) + [(loop_id, round_i)]
        for nid in body:
            key = inst_key(nid, path)
            if key not in rows or rows.get(key) is None:
                from thor.domain.models import WorkflowNodeRun
                node = graph.node_defs[nid]
                rows[key] = WorkflowNodeRun(
                    tenant_id=self.tenant_id, run_id=self.run_id,
                    workflow_id=getattr(self, "_workflow_id", ""),
                    node_id=key,
                    node_name=f"{node.get('name', nid)} 第{round_i + 1}轮",
                    node_type=str(node.get("type", "agent")),
                    iter=round_i + 1)
                db.add(rows[key])
            ctx[key] = {"status": "pending"}

    def _round_terminal(self, graph, loop_id, body, round_i, scope,
                        ctx) -> bool:
        """一轮终局：body 全部实例终态；内层循环节点还要求其全部轮次终局。"""
        path = parse_scope(scope) + [(loop_id, round_i)]
        for nid in body:
            key = inst_key(nid, path)
            status = ctx.get(key, {}).get("status")
            if status not in ("completed", "skipped", "failed"):
                return False
            if graph.node_defs[nid].get("type") == "loop":
                inner_scope = scope_of_key(key)
                inner = self._loop_state.get((nid, inner_scope))
                if not inner or inner.get("total", 0) <= 0:
                    return False
                if inner.get("rounds", 0) < inner["total"]:
                    return False
                if inner["total"] > 0 and not self._round_terminal(
                        graph, nid, self._loop_bodies.get(nid, []),
                        inner["total"] - 1, inner_scope, ctx):
                    return False
        return True

    def _ready(self, graph: WorkflowGraph, ctx: dict, rows: dict) -> list[str]:
        """主调度：原始节点 + 循环实例 + join 聚合判定。"""
        ready = []
        in_body = {nid for body in self._loop_bodies.values()
                   for nid in body}
        # 1) 循环实例空间（每个 (loop, scope) 已启动轮次独立分层）
        for (loop_id, scope), st in self._loop_state.items():
            body = self._loop_bodies.get(loop_id, [])
            for round_i in range(st.get("rounds", 0)):
                for nid in body:
                    key = inst_key(nid, parse_scope(scope)
                                   + [(loop_id, round_i)])
                    if ctx.get(key, {}).get("status") in (
                            "completed", "running", "skipped", "failed"):
                        continue
                    if self._inst_ready(graph, loop_id, body, round_i,
                                       scope, nid, ctx):
                        ready.append(key)
        # 2) 原始节点空间
        for nid in graph.node_defs:
            status = ctx.get(nid, {}).get("status")
            if status in ("completed", "running", "skipped", "failed"):
                continue
            if nid in in_body:
                continue  # 循环体节点由实例空间调度
            if graph.node_defs[nid].get("type") == "join":
                if self._join_ready(graph, nid, ctx, ""):
                    ready.append(nid)
                continue
            edges_in = graph.in_edges.get(nid, [])
            if not edges_in:
                ready.append(nid)
                continue
            ok = True
            for edge in edges_in:
                src = ctx.get(edge["from"], {})
                if edge.get("on_error"):
                    if src.get("status") != "failed":
                        ok = False
                        break
                    continue
                if src.get("status") != "completed":
                    ok = False
                    break
                when = edge.get("when")
                if when is not None:
                    value = src.get("output", {})
                    result = value.get("result") \
                        if isinstance(value, dict) else value
                    if str(bool(result)).lower() != str(when).lower():
                        ok = False
                        break
            if ok:
                ready.append(nid)
        return ready

    def _inst_ready(self, graph, loop_id, body, round_i, scope, nid,
                    ctx) -> bool:
        """循环体实例就绪判定：来源映射到同轮实例 / loop / 外部节点。"""
        # join 特判：按该轮作用域聚合就绪
        if graph.node_defs[nid].get("type") == "join":
            return self._join_ready(
                graph, nid, ctx, scope_of_path(
                    parse_scope(scope) + [(loop_id, round_i)]))
        edges_in = graph.in_edges.get(nid, [])
        if not edges_in:
            return True
        for edge in edges_in:
            src = edge["from"]
            if src == loop_id:
                src_status = ctx.get(f"{loop_id}{scope}", {}).get("status")
            elif src in body:
                src_def = graph.node_defs[src]
                if src_def.get("type") == "loop":
                    # 内层循环：要求其全部轮次终局（循环屏障）
                    src_inst = inst_key(src, parse_scope(scope)
                                        + [(loop_id, round_i)])
                    inner_scope = scope_of_key(src_inst)
                    inner = self._loop_state.get((src, inner_scope))
                    if not inner or inner.get("total", 0) <= 0:
                        return False
                    if inner.get("rounds", 0) < inner["total"]:
                        return False
                    if inner["total"] > 0 and not self._round_terminal(
                            graph, src, self._loop_bodies.get(src, []),
                            inner["total"] - 1, inner_scope, ctx):
                        return False
                    src_status = "completed"
                else:
                    src_status = ctx.get(inst_key(
                        src, parse_scope(scope) + [(loop_id, round_i)]),
                        {}).get("status")
            else:
                src_status = ctx.get(src, {}).get("status")
            if edge.get("on_error"):
                if src_status != "failed":
                    return False
                continue
            if src_status != "completed":
                return False
            when = edge.get("when")
            if when is not None:
                value = (ctx.get(inst_key(
                    src, parse_scope(scope) + [(loop_id, round_i)]), {})
                    .get("output") if src in body else ctx.get(src, {})
                    .get("output", {}))
                result = value.get("result") \
                    if isinstance(value, dict) else value
                if str(bool(result)).lower() != str(when).lower():
                    return False
        return True

    def _body_loop_of(self, src: str, scope: str) -> str | None:
        """src 在给定作用域下所属的循环体 loop_id（无则 None）。"""
        for (loop_id, sc), _st in self._loop_state.items():
            if sc == scope and src in self._loop_bodies.get(loop_id, []):
                return loop_id
        return None

    def _join_ready(self, graph: WorkflowGraph, join_id: str, ctx: dict,
                    scope: str) -> bool:
        """join 就绪：循环来源（同作用域）全部轮次终局 + 其它来源终局。

        scope 为 join 实例所在作用域（顶层 ""；循环体内如 "@l1:0"），
        嵌套时聚合的是该作用域下内层循环的全部轮次。
        """
        node = graph.node_defs[join_id]
        source = node.get("source")
        for edge in graph.in_edges.get(join_id, []):
            src = edge["from"]
            loop_id = self._body_loop_of(src, scope)
            if loop_id:
                if source and src in self._loop_bodies.get(source, []):
                    if loop_id != source:
                        return False  # 聚合目标必须是 join.source
                st = self._loop_state.get((loop_id, scope))
                if st is None or st.get("total", 0) <= 0:
                    # loop 尚未求值 items，不能放行
                    if ctx.get(f"{loop_id}{scope}", {}).get("status") \
                            != "completed":
                        return False
                    continue
                if st.get("rounds", 0) < st["total"]:
                    return False
                if st["total"] > 0 and not self._round_terminal(
                        graph, loop_id, self._loop_bodies.get(loop_id, []),
                        st["total"] - 1, scope, ctx):
                    return False
                continue
            status = ctx.get(src, {}).get("status")
            if status not in ("completed", "skipped"):
                return False
            when = edge.get("when")
            if when is not None and status == "completed":
                value = ctx.get(src, {}).get("output", {})
                result = value.get("result") \
                    if isinstance(value, dict) else value
                if str(bool(result)).lower() != str(when).lower():
                    return False
        return True

    def _propagate_skips(self, graph: WorkflowGraph, ctx: dict,
                         rows: dict) -> None:
        """condition 未命中分支及其下游递归标记 skipped（含循环实例）。"""
        changed = True
        while changed:
            changed = False
            # 原始空间
            for nid in graph.node_defs:
                if ctx.get(nid, {}).get("status") in (
                        "completed", "running", "skipped", "failed"):
                    continue
                edges_in = graph.in_edges.get(nid, [])
                if not edges_in:
                    continue
                sources = [ctx.get(e["from"], {}) for e in edges_in
                           if not e.get("on_error")]
                if sources and all(s.get("status") == "skipped"
                                  for s in sources):
                    ctx[nid] = {"status": "skipped"}
                    if nid in rows:
                        rows[nid].status = "skipped"
                    changed = True
                    continue
                for edge in edges_in:
                    if edge.get("on_error"):
                        continue
                    src = ctx.get(edge["from"], {})
                    when = edge.get("when")
                    if when is not None and \
                            src.get("status") == "completed":
                        value = src.get("output", {})
                        result = value.get("result") \
                            if isinstance(value, dict) else value
                        if str(bool(result)).lower() != str(when).lower():
                            ctx[nid] = {"status": "skipped"}
                            if nid in rows:
                                rows[nid].status = "skipped"
                            changed = True
                            break
            # 循环实例空间（每个 (loop, scope) 已启动轮次独立）
            for (loop_id, scope), st in self._loop_state.items():
                body = self._loop_bodies.get(loop_id, [])
                for round_i in range(st.get("rounds", 0)):
                    path = parse_scope(scope) + [(loop_id, round_i)]
                    for nid in body:
                        key = inst_key(nid, path)
                        if ctx.get(key, {}).get("status") in (
                                "completed", "running", "skipped",
                                "failed"):
                            continue
                        edges_in = graph.in_edges.get(nid, [])
                        if not edges_in:
                            continue
                        sources = []
                        for edge in edges_in:
                            if edge.get("on_error"):
                                continue
                            src = edge["from"]
                            if src == loop_id:
                                sources.append(ctx.get(
                                    f"{loop_id}{scope}", {}))
                            elif src in body:
                                sources.append(ctx.get(
                                    inst_key(src, path), {}))
                            else:
                                sources.append(ctx.get(src, {}))
                        if sources and all(
                                s.get("status") == "skipped"
                                for s in sources):
                            ctx[key] = {"status": "skipped"}
                            if key in rows and rows[key]:
                                rows[key].status = "skipped"
                            changed = True
                            continue
                        for edge in edges_in:
                            if edge.get("on_error"):
                                continue
                            src = edge["from"]
                            if src == loop_id:
                                src_state = ctx.get(f"{loop_id}{scope}", {})
                            elif src in body:
                                src_state = ctx.get(inst_key(src, path), {})
                            else:
                                src_state = ctx.get(src, {})
                            when = edge.get("when")
                            if when is not None and \
                                    src_state.get("status") == "completed":
                                value = src_state.get("output", {})
                                result = value.get("result") \
                                    if isinstance(value, dict) else value
                                if str(bool(result)).lower() != \
                                        str(when).lower():
                                    ctx[key] = {"status": "skipped"}
                                    if key in rows and rows[key]:
                                        rows[key].status = "skipped"
                                    changed = True
                                    break

    async def _handle_failure(self, db, run, graph, ctx, rows, ready,
                              results, usage, tools=None, policy=None,
                              mcp_tools=None) -> bool:
        """节点失败处理：有 on_error 容错边则执行修复分支；否则整体中止。
        返回 False 表示已整体失败（调用方结束）。

        无修复分支（整体中止）且工作流开启 compensate_on_failure 时，先对
        已成功完成的 tool 节点执行 Saga 补偿（见 ``_run_saga_compensation``），
        再落 failed——补偿不改变终态，只降低资损面（对齐
        engine/graph/dag.py 的 Saga 判定语义，接线到生产执行路径）。
        """
        failed_keys = [
            nid for nid, res in zip(ready, results)
            if isinstance(res, Exception)
            and not isinstance(res, WorkflowNodeWaiting)
        ]
        recovery: list[str] = []
        for key in failed_keys:
            nid = base(key)
            err = results[ready.index(key)]
            ctx[nid] = {"status": "failed", "error": str(err)[:2000]}
            for edge in graph.out_edges.get(nid, []):
                if edge.get("on_error") and \
                        edge["to"] not in recovery:
                    recovery.append(edge["to"])
        if not recovery:
            for row in rows.values():
                if row and row.status in (None, "pending"):
                    row.status = "skipped"
            # run.error 聚合失败节点根因（含子流程链），便于诊断
            errs = [str(results[ready.index(k)])[:500]
                    for k in failed_keys]
            run.status, run.error = "failed", \
                ("; ".join(errs)[:2000] or "node failed")
            run.finished_at = datetime.utcnow()
            event_payload = {"error": run.error}
            if graph.compensate_on_failure:
                compensated, comp_failed = \
                    await self._run_saga_compensation(
                        db, run, graph, ctx, rows, tools, policy,
                        mcp_tools, usage)
                ctx["__saga_compensation__"] = {
                    "compensated": compensated,
                    "compensation_failed": comp_failed,
                    "ledger": list(self._saga_ledger)}
                event_payload["compensated"] = compensated
                event_payload["compensation_failed"] = comp_failed
            await self._emit(db, "workflow.failed", event_payload)
            await self._persist(db, run, ctx)
            return False
        # 容错：失败节点的正常下游递归 skipped（排除修复分支）
        stack = []
        for key in failed_keys:
            for edge in graph.out_edges.get(base(key), []):
                if not edge.get("on_error"):
                    stack.append(edge["to"])
        while stack:
            nid = stack.pop()
            if nid in recovery:
                continue
            if ctx.get(nid, {}).get("status") in (
                    "completed", "running", "skipped"):
                continue
            ctx[nid] = {"status": "skipped"}
            if nid in rows and rows[nid]:
                rows[nid].status = "skipped"
            for edge in graph.out_edges.get(nid, []):
                if not edge.get("on_error"):
                    stack.append(edge["to"])
        # 修复节点进入待执行
        for rid in recovery:
            if ctx.get(rid, {}).get("status") in (
                    "completed", "running", "skipped"):
                continue
            ctx[rid] = {"status": "pending"}
            if rid in rows and rows[rid]:
                rows[rid].status = "pending"
        await self._emit(db, "workflow.node.recovered",
                         {"node": failed_keys, "recovery": recovery})
        await self._persist(db, run, ctx)
        return True

    def _saga_lookup(self, graph, rows, key: str):
        """按补偿账本 key 反查 (row, node_def) 二元组。

        批次F wave-7 任务Q 子任务2：key 有两种形状——
        - 普通节点 / loop 实例（`nid` 或 `nid@loop:round`）：走原逻辑，
          从主调度的 ``rows`` 字典 + ``base()``（只切 "@"）取值；
        - map 子节点实例（`child#map:idx`，见 ``_map_inst_key``）：主调度
          的 ``rows`` 字典里查不到（那些行只在 ``_get_or_create_map_child_
          row`` 里按需创建/查询，不进入顶层 ``rows``），改从
          ``self._map_child_rows`` 查行、剥离 "#" 后缀取原始子节点定义。
        两种格式互斥（"#" 与 "@" 不会同时出现在同一个 key 里——map 不支持
        嵌套在 loop 内，校验已保证），判断顺序不影响正确性。
        """
        if "#" in key and "@" not in key:
            child_id = key.split("#", 1)[0]
            return self._map_child_rows.get(key), graph.node_defs.get(
                child_id, {})
        return rows.get(key), graph.node_defs.get(base(key), {})

    async def _run_saga_compensation(self, db, run, graph, ctx, rows,
                                     tools, policy, mcp_tools,
                                     usage) -> tuple[list[str], list[str]]:
        """整体失败时对已成功完成的 tool/agent 节点按完成逆序执行 Saga 补偿。

        判定语义对齐 ``engine/graph/dag.py`` 的 ``Graph._compensate``：
        - 只回滚**已完成**的 ``tool``/``agent`` 节点；agent 节点声明的
          补偿动作也进入同一账本；
        - 补偿动作来自节点级 ``compensation: {tool, args}``；节点没声明的
          跳过——但 dag.py 是纯判定层可以静默，这里是接线到生产的执行路径，
          静默跳过等于制造无痕的资损口子，必须 emit 事件留痕；
        - 单个补偿失败不阻断其余节点的补偿（避免本可回滚的部分也留在
          失坏状态，扩大而不是缩小资损面）。

        批次F wave-7 任务Q 子任务2 补上 map 子节点：``self._completed_
        order`` 本就是全量真实完成顺序（``_execute_node`` 对任何 node_key
        ——含 map 子实例——完成时都会无条件 append，见该方法注释），此前
        只是查找阶段（``rows.get``/``node_defs.get(base(key))``）认不出
        "#" 格式的 key 而把它们静默滤掉。这里换成 ``_saga_lookup`` 统一
        处理两种 key 形状，map 子实例与主图节点在同一个逆序遍历里天然按
        真实完成时间交错——不需要为 map 单独开一个补偿阶段。
        """
        # 按真正完成的逆序：后完成的动作往往依赖先完成动作的结果，撤销
        # 顺序必须相反，否则可能对着已经不存在的前置状态做补偿
        completed = []
        for key in reversed(self._completed_order):
            row, node_def = self._saga_lookup(graph, rows, key)
            if row is not None and row.status == "completed" \
                    and str(node_def.get("type", "agent")) in {"tool", "agent"}:
                completed.append(key)
        compensated: list[str] = []
        compensation_failed: list[str] = []
        for key in completed:
            _row, node = self._saga_lookup(graph, rows, key)
            comp = node.get("compensation") or {}
            comp_tool = str(comp.get("tool") or "")
            if not comp_tool:
                node_context = {
                    "node_type": node.get("type", "agent"),
                    "version_quadruple": self._node_version_quadruple(node),
                }
                self._saga_ledger.append({"node": key,
                                          "node_type": node.get("type", "agent"),
                                          "version_quadruple": node_context["version_quadruple"],
                                          "status": "skipped",
                                          "reason": "no compensation declared"})
                await self._emit(db, "saga.compensation.skipped",
                                 {"run_id": self.run_id, "node": key,
                                  "reason": "no compensation declared",
                                  **node_context})
                continue
            # 转-1（结转，phase2-closure.md「Saga 补偿成功率无度量」）：
            # 事件本身在 F-6/F-22 已经落地，缺的是把 run_id/结果补进 payload
            # ——没有这两项，下游（3A2 Doris fact 表）拼不出「按 run/工具
            # 维度的补偿成功率」，只能数事件条数、算不出成功率。output 提前
            # 初始化为 None：异常可能发生在真正调用 comp_tool 之前（模板渲
            # 染/JSON 解析阶段），此时 except 分支不该引用一个未绑定的变量。
            output: str | None = None
            try:
                # map 子节点实例（"#" 格式）没有 "@"，_render_ctx 会原样
                # 返回外层 ctx——那里没有该元素的 item/index/兄弟节点输出
                # 这些细节。改用完成那一刻缓存/重建的 elem_ctx（见
                # __init__ 与 _run_graph 里 _map_completed_ctx 的说明），
                # 缺失时兜底回外层 ctx（不该发生：能进 completed 列表说明
                # 一定是 "completed" 状态，_map_completed_ctx 必然已写入，
                # 这里的 or ctx 只是防御性写法，不掩盖真实缺口）。
                if "#" in key and "@" not in key:
                    rctx = self._map_completed_ctx.get(key) or ctx
                else:
                    rctx = self._render_ctx(ctx, key)
                rendered = render_template(
                    json.dumps(comp.get("args") or {}, ensure_ascii=False),
                    rctx, json_mode=True)
                args = json.loads(rendered)
                if comp_tool.startswith("mcp."):
                    output = await mcp_call_tool(
                        db, self.tenant_id, comp_tool, args)
                else:
                    call = ToolCall(id=f"saga-{key}", name=comp_tool,
                                    args=args)
                    tool_ctx = ToolContext(
                        tenant_id=self.tenant_id, run_id=self.run_id,
                        session_id=f"wf-saga-{self.run_id}", db=db,
                        emit=self._emit, usage=usage)
                    registry = tools if tools is not None else \
                        ToolRegistry.for_tenant(policy)
                    output = await registry.execute(tool_ctx, call)
                try:
                    parsed = json.loads(output)
                except (json.JSONDecodeError, TypeError):
                    parsed = None
                if isinstance(parsed, dict) and \
                        set(parsed.keys()) == {"error"}:
                    raise RuntimeError(str(parsed["error"])[:500])
                compensated.append(key)
                self._saga_ledger.append({"node": key,
                                          "node_type": node.get("type", "agent"),
                                          "version_quadruple": self._node_version_quadruple(node),
                                          "tool": comp_tool, "status": "completed",
                                          "result": output[:2000]
                                          if isinstance(output, str) else None})
                await self._emit(db, "saga.compensation.completed",
                                 {"run_id": self.run_id, "node": key,
                                  "tool": comp_tool,
                                  "node_type": node.get("type", "agent"),
                                  "version_quadruple": self._node_version_quadruple(node),
                                  "result": output[:2000]
                                  if isinstance(output, str) else None})
            except Exception as exc:  # noqa: BLE001 — 补偿失败要继续补别的
                compensation_failed.append(key)
                self._saga_ledger.append({"node": key,
                                          "node_type": node.get("type", "agent"),
                                          "version_quadruple": self._node_version_quadruple(node),
                                          "tool": comp_tool, "status": "failed",
                                          "error": str(exc)[:500]})
                await self._emit(db, "saga.compensation.failed",
                                 {"run_id": self.run_id, "node": key,
                                  "tool": comp_tool,
                                  "node_type": node.get("type", "agent"),
                                  "version_quadruple": self._node_version_quadruple(node),
                                  "result": output[:2000]
                                  if isinstance(output, str) else None,
                                  "error": str(exc)[:500]})
        return compensated, compensation_failed

    def _render_ctx(self, ctx: dict, node_key: str) -> dict:
        """循环实例的渲染上下文：把各层同轮实例条目别名映射为原始节点 id，
        使循环体内模板 {{body.output.x}} / {{loop.output.item}} 正常取值。

        各层 loop 条目按轮次修正 item/index（并行模式共享键被多轮覆盖，
        不能直接用共享条目）。
        """
        if "@" not in str(node_key):
            return ctx
        _nid, path = parse_inst_key(node_key)
        render = dict(ctx)
        for depth, (loop_id, rnd) in enumerate(path):
            body = self._loop_bodies.get(loop_id, [])
            prefix_path = path[:depth]
            prefix = scope_of_path(prefix_path)
            # 该层 loop 当前轮条目：按轮次修正 item/index/count
            loop_key = f"{loop_id}{prefix}"
            entry = ctx.get(loop_key)
            if entry:
                out = dict(entry.get("output") or {})
                items = self._loop_state.get(
                    (loop_id, prefix), {}).get("items", [])
                out["item"] = items[rnd] if rnd < len(items) else None
                out["index"] = rnd
                out["count"] = len(items)
                render[loop_id] = {"status": "completed", "output": out}
            for body_nid in body:
                inst = inst_key(body_nid, prefix_path + [(loop_id, rnd)])
                if inst in ctx:
                    render[body_nid] = ctx[inst]
        return render

    @staticmethod
    def _node_version_quadruple(node: dict) -> dict[str, str]:
        """Extract the explicit graph-agent lineage without inventing versions."""
        return {
            "prompt_version": str(node.get("prompt_version") or ""),
            "model_version": str(node.get("model_version") or
                                  node.get("model") or ""),
            "playbook_version": str(node.get("playbook_version") or ""),
            "tool_version": str(node.get("tool_version") or ""),
        }

    async def _execute_node(self, db, run, workflow, node, ctx, row,
                            agents, tools, policy, usage, mcp_tools,
                            node_key=None) -> dict:
        node_key = node_key or str(node.get("id", ""))
        rctx = self._render_ctx(ctx, node_key)
        async with self._db_lock:
            row.status = "running"
            row.started_at = row.started_at or datetime.utcnow()
            row.input = {"ctx": {k: v for k, v in ctx.items()
                                 if k != "trigger"}}
            await db.flush()
        ntype = node.get("type", "agent")
        node_event_context = {
            "version_quadruple": self._node_version_quadruple(node),
            "node_type": ntype,
        }
        await self._emit(db, "workflow.node.started",
                         {"node": node_key, "name": node.get("name"),
                          **node_event_context})
        retries = max(0, int(node.get("retry") or 0))
        attempt = 0
        while True:
            try:
                if ntype == "agent":
                    output = await self._run_agent(
                        db, run, node, rctx, agents, tools, policy, usage,
                        mcp_tools)
                elif ntype == "tool":
                    output = await self._run_tool(
                        db, run, node, rctx, tools, policy, usage,
                        mcp_tools, node_key=node_key)
                elif ntype == "condition":
                    output = {"result": bool(eval_expression(
                        node.get("expression", ""), rctx))}
                elif ntype == "loop":
                    output = await self._run_loop(
                        db, run, node, rctx, row, node_key)
                elif ntype == "join":
                    output = await self._run_join(
                        db, run, node, ctx, node_key)
                elif ntype == "approval":
                    output = await self._run_approval(
                        db, run, node, rctx)
                elif ntype == "workflow":
                    output = await self._run_workflow_node(
                        db, run, node, rctx, node_key)
                elif ntype == "map":
                    output = await self._run_map(
                        db, run, node, rctx, row, node_key, agents, tools,
                        policy, usage, mcp_tools)
                else:
                    raise WorkflowValidationError(
                        f"unknown node type: {ntype}")
                # 并行执行下多协程共享同一 db session：row 的全部修改必须
                # 在 _db_lock 临界区内，避免锁内 flush 与锁外属性赋值交错
                # 导致属性变更历史被重置（output 不落库）
                async with self._db_lock:
                    row.output = output
                    row.status = "completed"
                    row.finished_at = datetime.utcnow()
                    row.error = ""
                    await db.flush()
                    self._completed_order.append(node_key)
                await self._emit(db, "workflow.node.completed",
                                 {"node": node_key,
                                  "name": node.get("name"),
                                  "output": output,
                                  **node_event_context})
                return output
            except WorkflowNodeWaiting:
                async with self._db_lock:
                    row.status = "waiting"
                    row.error = ""
                    await db.flush()
                raise
            except (GuardrailBlocked, WorkflowValidationError) as exc:
                # 非重试类失败（守卫拦截/子流程失败/校验错误）：
                # 节点直接落 failed，避免 row 停留在 running
                async with self._db_lock:
                    row.status = "failed"
                    row.finished_at = datetime.utcnow()
                    row.error = str(exc)[:2000]
                    await db.flush()
                raise
            except RunCancelled:
                raise
            except Exception as exc:  # noqa: BLE001
                attempt += 1
                async with self._db_lock:
                    row.attempts = attempt
                    row.error = str(exc)[:2000]
                    await db.flush()
                if attempt > retries:
                    async with self._db_lock:
                        row.status = "failed"
                        row.finished_at = datetime.utcnow()
                    await self._emit(db, "workflow.node.failed",
                                     {"node": node_key,
                                      "name": node.get("name"),
                                      "error": str(exc)[:500]})
                    async with self._db_lock:
                        await db.commit()
                    raise
                await asyncio.sleep(min(2 ** attempt, 30))

    # ---------- 节点执行 ----------
    async def _run_agent(self, db, run, node, ctx, agents, tools, policy,
                         usage, mcp_tools) -> dict:
        # WORKFLOW_AGENT_NODE_UNIFIED_RUNNER 默认关闭：下面这层 if 是关闭态
        # 与开启态之间唯一的分叉，关闭时原路径逐字节不变。开启态委托
        # _run_agent_unified（见该方法文档字符串——为何不是直接调用
        # runner.py 的统一 Runner、以及本委托到底"统一"了哪些部分）。
        if settings.WORKFLOW_AGENT_NODE_UNIFIED_RUNNER:
            return await self._run_agent_unified(
                db, run, node, ctx, agents, tools, policy, usage, mcp_tools)
        agent = agents.get(node.get("agent_name") or agents.default_name)
        prompt = render_template(node.get("prompt", ""), ctx)
        max_turns = max(1, int(node.get("max_turns") or 8))
        system = agent.instructions
        skill_names = [s for s in (node.get("skills") or []) if s]
        if skill_names:  # Skill = 业务 SOP，按节点配置注入
            async with self._db_lock:
                skills = (await db.execute(select(Skill).where(
                    Skill.tenant_id == self.tenant_id,
                    Skill.enabled == True,  # noqa: E712
                    Skill.name.in_(skill_names)))).scalars().all()
            for skill in skills:
                system += f"\n\n## Skill: {skill.name}\n{skill.instructions}"
        history = [{"role": "system", "content": system},
                   {"role": "user", "content": prompt}]
        router = ModelRouter.get()
        tenant_token = await BillingService.get_tenant_newapi_token(
            db, self.tenant_id)
        schemas = tools.schemas(only=agent.tool_names)
        if node.get("mcp", True):  # 默认暴露租户 MCP 业务工具
            schemas += list(mcp_tools.values())
        for _ in range(max_turns):
            if not await BillingService.check_monthly_quota(
                    db, self.tenant_id):
                raise GuardrailBlocked(
                    "monthly model token quota exceeded")
            result = await router.chat(agent.model, history, schemas,
                                       tenant_id=self.tenant_id,
                                       tenant_token=tenant_token)
            usage.add_tokens(result.usage, model=agent.model,
                             provider=result.provider,
                             cost_usd=result.cost_usd)
            if not result.tool_calls:
                # agent 输出若为 JSON 对象则解析为 dict，供下游
                # {{node.output.field}} 与条件表达式直接取值；
                # 真实 LLM 常包裹 markdown ```json 代码块，需提取后解析
                parsed = _extract_json_object(result.content)
                if parsed is not None:
                    return parsed
                return {"text": result.content}
            history.append(result.as_message())
            for call in result.tool_calls:
                output = await self._execute_tool(
                    db, run, tools, policy, usage, call, mcp_tools)
                history.append({"role": "tool", "tool_call_id": call.id,
                                "content": output})
        raise TimeoutError(
            f"agent node max turns exceeded: {node.get('name')}")

    async def _run_agent_unified(self, db, run, node, ctx, agents, tools,
                                 policy, usage, mcp_tools) -> dict:
        """WORKFLOW_AGENT_NODE_UNIFIED_RUNNER 开启时的 agent 节点执行路径。

        批次F 收口任务一（F-17 那堵墙的拆除点）：agent 节点的"工具调用决
        策循环"骨架不再是 workflow.py 自己维护的第三份实现，而是真正委托
        给 ``execution/runner.py::Runner.run_agent_turns``——见该方法文档
        字符串，那里详细说明了拆到什么程度、为什么这个程度是安全的边界。
        本函数现在只做三件事：

        1. 组装这条 agent 节点特有的素材：渲染 prompt、按节点配置注入
           skill、拼工具 schema 集合（内置工具 + 可选 MCP 工具）——这些
           与循环骨架无关，是"这条边"的业务参数，理应留在这里。
        2. 用闭包把 workflow 已有的、经受过 F-22/F-23 测试检验的执行原
           语（``self._execute_tool``/``self._execute_tools_parallel_
           unified``/``self._emit``，都不改一个字）包成
           ``run_agent_turns`` 期望的 hook 形状，传进去。
        3. 构造一个真正的 ``Runner`` 实例（``discipline`` 指向本
           ``WorkflowEngine`` 的 ``_db_lock``、commit 策略为 no-op——这个
           方法本身不摸 db，见 ``run_agent_turns`` 文档字符串，但实例化
           时仍然给出正确的纪律，而不是让它退化成默认的"假装独占 session"
           那个值）来跑这个循环，再把返回的最终文本按原有约定解析成
           dict（``{"text": ...}`` 兜底）。

        Critic（``LOOP_ENGINE_CRITIC_ENABLED``）/并行工具（``LOOP_ENGINE_
        PARALLEL_TOOLS``）/影子评测（``LOOP_ENGINE_SHADOW_ENABLED``）三项
        F-22/F-23 已经接好的能力，语义与旗标行为不因这次重构而改变——
        ``_execute_tool``/``_run_critic``/``_execute_tools_parallel_
        unified``/``_run_critic`` 等承载这些能力的方法本体完全没动，
        只是现在由 ``Runner.run_agent_turns`` 按正确的顺序调用它们，而不
        是由 workflow.py 自己内联的 for 循环调用。
        """
        agent = agents.get(node.get("agent_name") or agents.default_name)
        prompt = render_template(node.get("prompt", ""), ctx)
        max_turns = max(1, int(node.get("max_turns") or 8))
        system = agent.instructions
        skill_names = [s for s in (node.get("skills") or []) if s]
        if skill_names:  # Skill = 业务 SOP，按节点配置注入，同原路径
            async with self._db_lock:
                skills = (await db.execute(select(Skill).where(
                    Skill.tenant_id == self.tenant_id,
                    Skill.enabled == True,  # noqa: E712
                    Skill.name.in_(skill_names)))).scalars().all()
            system = inject_skill_instructions(system, skills)
        # Assemble through ContextStrategy (same seam as Runner._build_history)
        # so SemanticaContextStrategy covers workflow agent nodes too. When
        # SEMANTICA_CONTEXT_ENABLED is off, DefaultContextStrategy produces
        # exactly [system, user] — byte-identical to the old inline history.
        from thor.engine.harness.context import (
            ContextBudget, ContextMaterial, DefaultContextStrategy)
        context_strategy = None
        if settings.SEMANTICA_CONTEXT_ENABLED:
            from thor.engine.harness.semantica_strategy import (
                SemanticaContextStrategy)
            context_strategy = SemanticaContextStrategy(self.tenant_id)
            await context_strategy.prefetch(db, prompt)
        assembled = (context_strategy or DefaultContextStrategy()).assemble(
            ContextMaterial(system_prompt=system, user_message=prompt),
            ContextBudget(max_tokens=getattr(
                settings, "CONTEXT_MAX_TOKENS", 1_000_000)),
        )
        history = list(assembled.messages)
        router = ModelRouter.get()
        tenant_token = await BillingService.get_tenant_newapi_token(
            db, self.tenant_id)
        schemas = tools.schemas(only=agent.tool_names)
        if node.get("mcp", True):  # 默认暴露租户 MCP 业务工具，同原路径
            schemas += list(mcp_tools.values())

        async def _check_quota():
            return await BillingService.check_monthly_quota(db, self.tenant_id)

        async def _execute_serial(call):
            return await self._execute_tool(
                db, run, tools, policy, usage, call, mcp_tools,
                critic_model=agent.model)

        async def _execute_parallel(calls):
            return await self._execute_tools_parallel_unified(
                db, run, tools, policy, usage, calls)

        async def _on_terminated(*, reason, turn, cost_usd):
            await self._emit(db, "loop.terminated",
                             {"reason": reason, "turn": turn,
                              "cost_usd": cost_usd, "node": node.get("id")})

        shadow_hook = None
        if settings.LOOP_ENGINE_SHADOW_ENABLED:
            # 二期引擎接入验证：默认关闭，开启时也在真实完成逻辑之后才
            # 触发，且自己兜底全部异常（见 shadow_eval.py）——不会影响、
            # 不会延迟、不会阻断已经产生的真实结果。
            async def shadow_hook(*, history, schemas):
                from thor.execution.shadow_eval import shadow_evaluate_run
                await shadow_evaluate_run(
                    tenant_id=self.tenant_id, run_id=self.run_id,
                    history=history, tools=schemas,
                    model=agent.model, tenant_token=tenant_token)

        # discipline：本方法本身不做任何 db 读写（全部 db 触碰都在上面
        # 几个闭包内部，闭包已经在用 self._db_lock 这份正确的并发纪律），
        # 见 Runner.run_agent_turns 文档字符串"workflow 侧不再要求独占
        # session"一节。这里仍然显式构造正确的 SessionDiscipline（而不是
        # 让 Runner 默认落到 SessionDiscipline.exclusive()）：commit_fn
        # 是 no-op——workflow 自己的提交时机由 _persist()/_execute_node()
        # 统一管理，不该让这个 Runner 实例额外触发一次独立 commit。
        async def _no_commit(_db):
            return None

        turn_runner = Runner(
            self.tenant_id, self.run_id,
            discipline=SessionDiscipline(
                lock_factory=lambda: self._db_lock, commit_fn=_no_commit,
                commits_transaction=False),
            context_strategy=context_strategy)
        try:
            content = await turn_runner.run_agent_turns(
                model=agent.model, history=history, schemas=schemas,
                tenant_token=tenant_token, router=router, usage=usage,
                max_turns=max_turns, check_quota=_check_quota,
                execute_serial=_execute_serial,
                execute_parallel=_execute_parallel,
                parallel_enabled=settings.LOOP_ENGINE_PARALLEL_TOOLS,
                parallel_whitelist=PARALLEL_SAFE_TOOLS,
                requires_approval=lambda name: tools.requires_approval(
                    name, policy),
                termination_enabled=settings.LOOP_ENGINE_TERMINATION_ENABLED,
                max_cost_usd_setting=settings.LOOP_ENGINE_MAX_COST_USD,
                on_terminated=_on_terminated, shadow_hook=shadow_hook)
        except TimeoutError:
            # run_agent_turns 是域无关的通用消息；这里换回节点级别的、
            # 与旗标关闭时原路径逐字节一致的报错文案。
            raise TimeoutError(
                f"agent node max turns exceeded: {node.get('name')}") from None
        parsed = _shared_extract_json_object(content)
        if parsed is not None:
            return parsed
        return {"text": content}

    async def _run_tool(self, db, run, node, ctx, tools, policy, usage,
                        mcp_tools, node_key=None) -> dict:
        tool_name = str(node.get("tool_name", ""))
        raw_args = node.get("args") or {}
        rendered = render_template(json.dumps(raw_args, ensure_ascii=False),
                                   ctx, json_mode=True)
        args = json.loads(rendered)
        # 幂等缓存 key 需含实例 key：循环各轮同一节点互不串扰
        call_id = f"wf-{node_key or node.get('id')}"
        output = await self._execute_tool(
            db, run, tools, policy, usage,
            ToolCall(id=call_id, name=tool_name, args=args),
            mcp_tools)
        try:
            parsed = json.loads(output)
        except json.JSONDecodeError:
            return {"text": output}
        if isinstance(parsed, dict) and set(parsed.keys()) == {"error"}:
            raise RuntimeError(f"tool {tool_name} error: "
                               f"{str(parsed['error'])[:500]}")
        return parsed if isinstance(parsed, dict) else {"value": parsed}

    async def _run_loop(self, db, run, node, ctx, row, node_key) -> dict:
        """loop 节点：求值 items 列表，注册该作用域迭代状态，由调度器展开。

        node_key 决定作用域（嵌套时如 'l2@l1:0'，顶层为 'l1'）。
        """
        loop_id = base(node_key)
        scope = scope_of_key(node_key)
        items_expr = str(node.get("items", "")).strip()
        rendered = render_template(items_expr, ctx, json_mode=True)
        try:
            items = json.loads(rendered) if rendered else []
        except json.JSONDecodeError:
            # 兜底：逗号/空白分隔
            items = [s.strip() for s in rendered.split(",")
                     if s.strip()] if rendered else []
        if not isinstance(items, list):
            items = [items]
        max_iter = max(0, int(node.get("max_iter") or 100))
        if max_iter:
            items = items[:max_iter]
        mode = str(node.get("mode") or "serial")
        timeout = max(0, int(node.get("timeout_sec") or 0))
        st = self._loop_state.setdefault(
            (loop_id, scope), self._new_loop_state())
        st["total"] = len(items)
        st["items"] = items
        st["mode"] = mode
        st["timeout"] = timeout
        st["started_at"] = st.get("started_at") or time.monotonic()
        return {"count": len(items), "items": items, "scope": scope,
                "mode": mode, "timeout_sec": timeout}

    async def _run_join(self, db, run, node, ctx, node_key) -> dict:
        """join 节点：聚合循环各轮结果或并行分支输出，按 aggregate 归并。"""
        graph = self._graph
        join_id = base(node_key)
        scope = scope_of_key(node_key)
        source = node.get("source")
        body = self._loop_bodies.get(source, []) if source else []
        st = self._loop_state.get((source, scope)) if source else None
        total = st["total"] if st else 0
        results = []
        for edge in graph.in_edges.get(join_id, []):
            src = edge["from"]
            if source and src in body:
                for i in range(total):
                    key = inst_key(src, parse_scope(scope) + [(source, i)])
                    if ctx.get(key, {}).get("status") == "completed":
                        results.append(ctx[key].get("output"))
            elif ctx.get(src, {}).get("status") == "completed":
                results.append(ctx.get(src).get("output"))
        return self._aggregate(node, results)

    @staticmethod
    def _aggregate(node: dict, results: list) -> dict:
        """join 聚合：list（原样）/ sum（数值求和）/ avg（平均）/
        concat（字符串拼接）。"""
        agg = str(node.get("aggregate") or "list")
        count = len(results)

        def scalar(r):
            if isinstance(r, dict):
                return r.get("value", r.get("text"))
            return r

        if agg == "sum":
            total = 0.0
            for r in results:
                try:
                    total += float(scalar(r))
                except (TypeError, ValueError):
                    pass
            return {"total": total, "count": count}
        if agg == "avg":
            total, n = 0.0, 0
            for r in results:
                try:
                    total += float(scalar(r))
                    n += 1
                except (TypeError, ValueError):
                    pass
            return {"avg": total / n if n else 0.0, "count": count}
        if agg == "concat":
            sep = str(node.get("separator") or ", ")
            text = sep.join(str(scalar(r)) for r in results)
            return {"text": text, "count": count}
        return {"results": results, "count": count}

    @staticmethod
    def _map_inst_key(map_id: str, child_id: str, idx: int) -> str:
        """map 子节点实例 key：与 loop 的 `nid@loop:round` 格式故意不同
        （用 `#` 分隔、无 `@`），确保 parse_inst_key/_render_ctx 等一整套
        循环机制不会把它误认成循环实例——两套机制在“形状”上就互不相交，
        不依赖调用顺序或额外判断，见 _run_map 文档字符串第 2 条。"""
        return f"{child_id}#{map_id}:{idx}"

    async def _run_map(self, db, run, node, ctx, row, node_key, agents,
                       tools, policy, usage, mcp_tools) -> dict:
        """map 节点：对 items 列表做有界并发扇出，body 节点序列按元素
        独立执行，reduce 归并结果（批次 F 动态图第一块 primitive）。

        与 loop 的关键差异（为什么不直接扩展 loop，请读完再改）：
        loop 的循环体由主调度器（_ready/_advance_loops/_join_ready/
        _propagate_skips + _run_graph 结尾的 missing 完整性检查）统一
        接入全图调度，换来嵌套/条件分支/join 的完整表达力，但天然没有
        并发上限，失败语义也只能复用整图的失败/on_error 容错。要给
        map 加"有界并发 + fail-fast/continue_on_error"若同样接入主调度
        器，需要同时改造上面五处共享状态——F-5/F-17 两波都是在这类并发
        改造上因 session 纪律翻车。本波选择更保守、审计成本低的边界：

        1. body 是私有子图，不进主调度器。map 的 body 节点（校验时已
           强制要求它们在图里 0 条边、类型只能是 agent/tool/condition）
           完全由本函数自己驱动执行——按 node["body"] 声明的顺序对每个
           元素串行跑（这是能力上的简化，不是并发上的简化：元素之间才
           是并发维度），每个元素的 body 链用 asyncio.Semaphore(
           max_concurrency) 控温。这样 _ready()/_advance_loops() 等主
           调度状态完全不需要认识"map"这个概念，零风险接触既有 loop
           调度逻辑。
        2. 子节点实例 key 用 `#` 分隔（见 _map_inst_key），不是 loop 的
           `@`——这不是审美选择：_init_loop_state 只要在任何持久化行的
           node_id 里看到 "@" 就会把它当成循环实例去解析并往
           self._loop_state 里写入轮次计数；如果 map 子实例也用 "@"，
           一旦 resume 时这些行已经落库，_init_loop_state 会把 map 的
           id 误当成一个"total=0 但 rounds>0"的循环去登记，_ready() 的
           循环实例空间分支会据此重新把这些子节点当成"就绪的循环实例"
           派给主 gather 再跑一遍——与本函数内部的执行重复调度，且
           `rows.get(那个 key)` 在主调度侧根本查不到对应的 WorkflowNodeRun
           （这些行只在本函数内部按需创建/查询，不在 _run_graph 的顶层
           `rows` 字典里），会在 _execute_node 里对 None 取属性直接崩溃。
           实测这个坑只有在“resume 且已有 map 子实例行落库”时才会触发，
           首次执行不会暴露——所以用不同分隔符从形状上斩断，而不是加
           更多判断去防它。
        3. resume：子节点实例行按 (run_id, node_id=_map_inst_key(...))
           直接查库判定是否已完成（同 loop“不重跑已完成实例”的语义），
           每完成一个子节点即 commit（而不是等一整轮），保证 map 内部
           进度能在崩溃后逐节点续跑，不必整个 map 从头重来。
        4. 失败语义（写在这里是唯一权威来源，其余地方不复述）：
           默认（continue_on_error 未开启）fail-fast——任一元素失败，
           不再启动新的子节点执行（对已获得并发槽、正在执行中的兄弟
           不做 asyncio.Task.cancel() 强行打断：打断可能发生在
           _db_lock 临界区或工具调用途中，为保状态一致宁可让它跑完当前
           这一步，是协作式取消而不是抢占式），随后本函数整体 raise，
           复用 _execute_node 既有的 retry/failed 落库路径——map 节点
           本身按普通节点失败处理，可以挂 on_error 容错边，也能被
           compensate_on_failure 覆盖到（因为它和其它节点一样只是"这个
           节点失败了"，Saga 补偿判定见下一条）。continue_on_error=True
           时不 raise，返回 {results, errors, count}，errors[i] 为
           None 或错误信息，results[i] 为该元素成功时的输出（失败元素
           为 None）——节点本身算完成。
        5. 与 Saga 补偿的交互（批次F wave-7 任务Q 子任务2 接线，此前是
           已知缺口，现已补上）：map 节点自己的类型是 "map" 不是 "tool"，
           不会被 _run_saga_compensation 当成可补偿节点选中——map 这个
           节点本身不需要补偿，需要补偿的是它内部**已完成**的 body 子
           节点。子节点实例 key（`#` 格式）与 self._completed_order 的
           关系：_execute_node 对任何 node_key（含 map 子实例）完成时都
           无条件 append，所以 self._completed_order 里天然已经按真实完
           成顺序混着主图节点与 map 子实例；缺的只是 _run_saga_
           compensation 原本的查找逻辑（`rows.get`/`node_defs.get(base(
           key))`）认不出 "#" 格式。现在换成 `_saga_lookup` 统一处理两
           种 key 形状——`rows` 字典（顶层节点）查不到的 "#" 格式 key 改
           查 `self._map_child_rows`（`_get_or_create_map_child_row` 维
           护，resume 时从持久化行重建），渲染补偿 args 用的上下文也不
           是触发 Saga 时刻的外层 ctx（那里没有该元素的 item/index），
           而是完成那一刻缓存/重建的 `self._map_completed_ctx[key]`
           （即当时的 elem_ctx，含 item/index 与同一元素内先跑完的兄弟
           body 节点输出）。失败语义随之天然成立，不需要额外分支：
           fail-fast 中断时已经完成的元素——它们的子节点已经真的
           "completed" 落库，会被补偿；continue_on_error 时失败的元素从
           未到达 `_execute_node` 的成功落库分支，不会进入 self.
           _completed_order，不会被补偿，成功的元素则一样会被补偿。
        """
        map_id = base(node_key)  # node_key 本身不含 "@"（校验已禁止
                                  # map 嵌套在 loop 内），base() 是恒等映射
        items_expr = str(node.get("items", "")).strip()
        rendered = render_template(items_expr, ctx, json_mode=True)
        try:
            items = json.loads(rendered) if rendered else []
        except json.JSONDecodeError:
            raise WorkflowValidationError(
                f"map 节点 {node.get('name')} 的 items 渲染结果不是合法 "
                f"JSON: {items_expr}") from None
        if not isinstance(items, list):
            raise WorkflowValidationError(
                f"map 节点 {node.get('name')} 的 items 表达式必须渲染为 "
                f"list，实际类型: {type(items).__name__}")
        if not items:
            return {"results": [], "errors": [], "count": 0}

        body = [str(b) for b in (node.get("body") or [])]
        max_conc = max(1, min(20, int(node.get("max_concurrency") or 5)))
        continue_on_error = bool(node.get("continue_on_error", False))
        reduce_mode = str(node.get("reduce") or "collect")
        graph = self._graph

        sem = asyncio.Semaphore(max_conc)
        stop = False  # fail-fast 协作式停止标志（闭包读写，单事件循环无需锁）
        results: list = [None] * len(items)
        errors: list = [None] * len(items)

        async def run_one(idx: int) -> None:
            nonlocal stop
            if stop:
                return
            async with sem:
                if stop:
                    return
                elem_ctx = dict(ctx)
                elem_ctx[map_id] = {"status": "completed", "output": {
                    "item": items[idx], "index": idx, "count": len(items)}}
                last_output: dict = {}
                for child_id in body:
                    if stop and not continue_on_error:
                        return
                    child_key = self._map_inst_key(map_id, child_id, idx)
                    child_row = await self._get_or_create_map_child_row(
                        db, graph, child_id, child_key, idx)
                    if child_row.status == "completed":
                        last_output = child_row.output or {}
                    else:
                        try:
                            last_output = await self._execute_node(
                                db, run, None, graph.node_defs[child_id],
                                elem_ctx, child_row, agents, tools, policy,
                                usage, mcp_tools, node_key=child_key)
                        except Exception as exc:  # noqa: BLE001
                            errors[idx] = str(exc)[:500]
                            if not continue_on_error:
                                stop = True
                            return
                        # Saga 补偿账本（批次F wave-7 任务Q 子任务2）：记下
                        # 这个子节点实例完成那一刻的渲染上下文（在下面
                        # elem_ctx[child_id] 写入自己的输出之前拍快照，与
                        # _execute_node 自己落库 row.input["ctx"] 时用的是
                        # 同一个 elem_ctx，逐字节等价）。是否真的需要补偿
                        # （有没有声明 compensation、类型是不是 tool）留给
                        # _run_saga_compensation 在触发时判定——这里不重复
                        # 那份判断，只管"忠实存下当时的上下文"。
                        self._map_completed_ctx[child_key] = dict(elem_ctx)
                        # 逐节点提交：map 内部进度可独立于所在轮次落库，
                        # resume 时按已完成子实例跳过（见文档字符串第 3
                        # 条）。commit 会把本协程 + 并发中的其它元素协程
                        # 此刻已 flush 的改动一起落盘，这与主调度器每轮
                        # 末尾 _persist() 的提交粒度是同一纪律，不冲突。
                        async with self._db_lock:
                            await db.commit()
                    elem_ctx[child_id] = {"status": "completed",
                                          "output": last_output}
                results[idx] = last_output

        await asyncio.gather(*[run_one(i) for i in range(len(items))])

        if any(e is not None for e in errors) and not continue_on_error:
            first = next(e for e in errors if e is not None)
            raise RuntimeError(
                f"map 节点 {node.get('name')} 元素执行失败（fail-fast，"
                f"已停止派发未开始的元素): {first}")

        if reduce_mode == "collect":
            return {"results": results, "errors": errors, "count": len(items)}
        agg_node = {"aggregate": reduce_mode}
        if node.get("separator"):
            agg_node["separator"] = node["separator"]
        output = self._aggregate(
            agg_node, [r for r in results if r is not None])
        output["errors"] = errors
        return output

    async def _get_or_create_map_child_row(self, db, graph, child_id,
                                           child_key, idx):
        """map 子节点实例行：按 (run_id, node_id=child_key) 查库复用，
        不存在则新建——resume 语义的落地点（见 _run_map 文档字符串第 3
        条）。所有 select/db.add/flush 都在 _db_lock 临界区内，遵守
        并发落库纪律（workflow.py 顶部 L1286 附近的注释）。

        同时登记进 self._map_child_rows（批次F wave-7 任务Q 子任务2 新增
        ——Saga 补偿账本用它判定 map 子实例是否真的 completed，见
        _saga_lookup）：这是本函数唯一的 map 子实例行入口，新建/复用两条
        路径都要登记，否则本进程内新创建的行永远进不了补偿账本。"""
        from thor.domain.models import WorkflowNodeRun
        async with self._db_lock:
            existing = (await db.execute(select(WorkflowNodeRun).where(
                WorkflowNodeRun.run_id == self.run_id,
                WorkflowNodeRun.node_id == child_key))).scalar_one_or_none()
            if existing is not None:
                self._map_child_rows[child_key] = existing
                return existing
            node_def = graph.node_defs[child_id]
            child_row = WorkflowNodeRun(
                tenant_id=self.tenant_id, run_id=self.run_id,
                workflow_id=getattr(self, "_workflow_id", ""),
                node_id=child_key,
                node_name=f"{node_def.get('name', child_id)} 元素{idx + 1}",
                node_type=str(node_def.get("type", "agent")), iter=idx + 1)
            db.add(child_row)
            await db.flush()
            self._map_child_rows[child_key] = child_row
            return child_row

    async def _run_approval(self, db, run, node, ctx) -> dict:
        """approval 节点：创建审批请求并等待人工 approve/reject。

        timeout_sec 超时后自动拒绝（approved=False, reason=timeout）。
        """
        from thor.domain.models import (ApprovalRequest, ApprovalStatus)
        node_id = str(node.get("id"))
        title = render_template(str(node.get("title") or "请审批"), ctx)
        desc = render_template(str(node.get("description") or ""), ctx)
        approvers = node.get("approvers") or []
        timeout_sec = max(1, int(node.get("timeout_sec") or 3600))
        approval = ApprovalRequest(
            tenant_id=self.tenant_id, run_id=self.run_id,
            tool_call_id=node_id, tool_name="approval",
            tool_args={"title": title, "description": desc,
                       "approvers": approvers},
            requested_by=run.requested_by or "")
        async with self._db_lock:
            db.add(approval)
            await db.flush()
            run.status = "awaiting_approval"
            self._pending_approval = {"approval_id": approval.id,
                                      "node": node_id}
            await db.commit()
        await self._emit(db, "approval.required",
                         {"approval_id": approval.id, "node": node_id,
                          "title": title, "description": desc})
        approved, reason = await self._wait_approval(
            db, approval, timeout_sec)
        if not approved and reason == "timeout":
            # 超时自动拒绝：落库，避免悬空审批
            async with self._db_lock:
                pending = await db.get(ApprovalRequest, approval.id)
                if pending and pending.status == ApprovalStatus.pending:
                    pending.status = ApprovalStatus.rejected
                    pending.reason = "timeout"
                    await db.commit()
        async with self._db_lock:
            run.status = "running"
            self._pending_approval = None
            await db.commit()
        await self._emit(db, "approval.decided",
                         {"approval_id": approval.id,
                          "approved": approved, "reason": reason})
        return {"approved": approved, "reason": reason,
                "result": bool(approved)}

    async def _wait_approval(self, db, approval, timeout_sec=3600) -> tuple:
        """双通道等待：redis 通知（ApprovalService.notify）或 DB 状态变更。
        超时返回 (False, 'timeout')。"""
        from thor.domain.models import ApprovalStatus
        from thor.llm_runtime.approval import ApprovalService
        key = ApprovalService._key(
            self.tenant_id, self.run_id, approval.tool_call_id)
        deadline = time.monotonic() + max(1, timeout_sec)
        while time.monotonic() < deadline:
            await self._check_cancel()
            val = await redis_client.get(key)
            if val:
                data = json.loads(val)
                return bool(data["approved"]), str(data.get("approver", ""))
            pending = None
            async with self._db_lock:
                pending = await db.get(ApprovalRequest, approval.id)
            if pending and pending.status != ApprovalStatus.pending:
                return (pending.status == ApprovalStatus.approved,
                        pending.reason or pending.decided_by or "")
            await asyncio.sleep(5)
        return False, "timeout"

    async def _run_workflow_node(self, db, run, node, ctx,
                                 node_key) -> dict:
        """workflow 节点：调用另一个工作流（子流程协同）。

        wait=True 创建持久 wait 并挂起父流程，恢复后从原节点消费结果；
        wait=False 仅入队异步触发。
        """
        target_id = str(node.get("workflow_id") or "")
        if not target_id:
            raise WorkflowValidationError(
                f"workflow 节点 {node.get('name')} 缺少 workflow_id")
        async with self._db_lock:
            target = await db.get(WorkflowDef, target_id)
        if not target or target.tenant_id != self.tenant_id:
            raise WorkflowValidationError(
                f"workflow 节点 {node.get('name')} 引用的编排不存在: "
                f"{target_id}")
        if not target.enabled:
            raise WorkflowValidationError(
                f"workflow 节点 {node.get('name')} 引用的编排未启用: "
                f"{target.name}")
        depth = int((run.context or {}).get("__wf_depth") or 0) + 1
        if depth > self.MAX_WORKFLOW_DEPTH:
            raise WorkflowValidationError(
                f"workflow 嵌套深度超过上限 {self.MAX_WORKFLOW_DEPTH}")
        raw = json.dumps(node.get("payload") or {}, ensure_ascii=False)
        try:
            payload = json.loads(
                render_template(raw, ctx, json_mode=True))
        except (json.JSONDecodeError, TypeError, ValueError):
            raise WorkflowValidationError(
                f"workflow 节点 {node.get('name')} 的 payload 渲染失败") \
                from None
        if not isinstance(payload, dict):
            payload = {"value": payload}
        wait = bool(node.get("wait", True))
        timeout = max(0, int(node.get("timeout_sec") or 3600))
        if not run.invocation_id:
            raise WorkflowValidationError(
                f"workflow run {run.id} has no Invocation identity")
        if wait:
            async with self._db_lock:
                existing_wait = await db.scalar(select(ExecutionWait).where(
                    ExecutionWait.tenant_id == self.tenant_id,
                    ExecutionWait.parent_execution_kind == "workflow_run",
                    ExecutionWait.parent_execution_id == run.id,
                    ExecutionWait.parent_node_id == node_key,
                ))
            if existing_wait:
                return await self._resolve_workflow_wait(
                    db, existing_wait, target.name)
        # The child must use its own session to avoid interleaving its commit
        # with parallel parent nodes.  Persist the parent node-start event and
        # running state first; otherwise SQLite's single writer blocks the
        # child session before it can create the child run.
        async with self._db_lock:
            await db.commit()
        # 子流程创建/轮询使用独立 session：避免与并行节点共享
        # session 的 flush/commit 交错（见并发落库踩坑）
        async with tenant_session(self.tenant_id) as sub_db:
            sub = await WorkflowEngine.start(
                sub_db, tenant_id=self.tenant_id, workflow=target,
                trigger="subworkflow", payload=payload,
                requested_by=run.requested_by or "",
                parent_run_id=self.run_id, parent_node_id=node_key,
                depth=depth,
                parent_invocation_id=run.invocation_id,
                parent_execution_kind="workflow_run",
                parent_execution_id=run.id,
                invocation_callsite_id=(
                    f"workflow-node:{run.workflow_id}:{node_key}"),
                invocation_iteration_path=node_key,
                durable_wait=wait,
                wait_deadline_at=(
                    datetime.utcnow() + timedelta(seconds=(timeout or 3600))
                    if wait else None))
            sub_id = sub.id
            if not wait:
                return {"run_id": sub_id, "status": "queued",
                        "async": True}
        async with self._db_lock:
            durable_wait = await db.scalar(select(ExecutionWait).where(
                ExecutionWait.tenant_id == self.tenant_id,
                ExecutionWait.parent_execution_kind == "workflow_run",
                ExecutionWait.parent_execution_id == run.id,
                ExecutionWait.parent_node_id == node_key,
            ))
        if not durable_wait:
            raise WorkflowValidationError(
                f"子流程 {target.name} 缺少持久等待记录: {sub_id}")
        return await self._resolve_workflow_wait(
            db, durable_wait, target.name)

    async def _resolve_workflow_wait(
            self, db, wait: ExecutionWait, target_name: str) -> dict:
        """Consume a ready result or suspend without creating another child."""
        async with self._db_lock:
            if wait.status == "pending":
                child = await db.get(WorkflowRun, wait.child_execution_id)
                if child and child.status in \
                        ExecutionWaitService.TERMINAL_CHILD_STATUSES:
                    await ExecutionWaitService.settle_workflow_child(
                        db, child_run=child)
            if wait.status == "pending":
                raise WorkflowNodeWaiting(wait.id)
            if wait.status not in {"ready", "consumed"}:
                raise WorkflowValidationError(
                    f"子流程 {target_name} 等待状态无效: {wait.status}")
            result = dict(wait.result or {})
            result_status = str(
                wait.result_status or result.get("status") or "")
            error = str(wait.error or "")[:300]
            if wait.status == "ready":
                wait.status = "consumed"
                wait.consumed_at = datetime.utcnow()
                await db.flush()
        if result_status == "completed":
            return result
        if result_status == "timed_out":
            raise WorkflowValidationError(
                f"子流程 {target_name} 等待超时: {wait.child_execution_id}")
        raise WorkflowValidationError(
            f"子流程 {target_name} {result_status or 'failed'}: "
            f"{error}")

    async def _trigger_on_complete(self, db, run, workflow, ctx) -> None:
        """完成时联动：按 on_complete 配置触发其他编排（异步入队）。"""
        if not run.invocation_id:
            log.warning("workflow %s has no Invocation; skipping on_complete",
                        run.id)
            return
        for item in (workflow.on_complete or []):
            target_id = str(item.get("workflow_id") or "")
            if not target_id:
                continue
            if target_id == workflow.id:
                log.warning("workflow %s on_complete 指向自身，已跳过",
                            workflow.id)
                continue
            target = await db.get(WorkflowDef, target_id)
            if not target or target.tenant_id != self.tenant_id:
                log.warning("workflow %s on_complete 目标不存在: %s",
                            workflow.id, target_id)
                continue
            if not target.enabled:
                log.warning("workflow %s on_complete 目标未启用: %s",
                            workflow.id, target.name)
                continue
            raw = json.dumps(item.get("payload") or {}, ensure_ascii=False)
            try:
                payload = json.loads(
                    render_template(raw, ctx, json_mode=True))
            except (json.JSONDecodeError, TypeError, ValueError):
                payload = {}
            depth = int((run.context or {}).get("__wf_depth") or 0) + 1
            if depth > self.MAX_WORKFLOW_DEPTH:
                log.warning("workflow %s on_complete 联动深度超限，跳过",
                            workflow.id)
                continue
            async with tenant_session(self.tenant_id) as sub_db:
                await WorkflowEngine.start(
                    sub_db, tenant_id=self.tenant_id, workflow=target,
                    trigger="on_complete", payload=payload,
                    requested_by=run.requested_by or "",
                    parent_run_id=self.run_id, depth=depth,
                    parent_invocation_id=run.invocation_id,
                    parent_execution_kind="workflow_run",
                    parent_execution_id=run.id,
                    invocation_callsite_id=(
                        f"workflow-on-complete:{run.workflow_id}"))
            log.info("workflow %s completed -> trigger %s",
                     workflow.id, target.name)

    async def _execute_tool(self, db, run, tools, policy, usage, call,
                            mcp_tools=None, *, critic_model: str = "") -> str:
        """``critic_model``（批次F wave-7 任务Q 子任务1 新增，默认空串=不
        跑 Critic）：非空且该调用命中 ``requires_approval`` 且
        ``settings.LOOP_ENGINE_CRITIC_ENABLED`` 开启时，审批之前先跑一次
        Critic 否决判定。只有 ``_run_agent_unified``（旗标
        WORKFLOW_AGENT_NODE_UNIFIED_RUNNER 开启时的统一路径）会传非空
        model；tool 节点（``_run_tool``）与非统一路径的 agent 节点
        （``_run_agent``）都不传，保持"两项都只在旗标开启的统一路径生
        效，关闭态零 diff"——不因为全局打开 LOOP_ENGINE_CRITIC_ENABLED
        就意外影响这些路径。"""
        if str(call.name).startswith("mcp."):
            await self._emit(db, "tool.call",
                             {"id": call.id, "name": call.name,
                              "args": call.args})
            output = await mcp_call_tool(db, self.tenant_id, call.name,
                                         call.args)
            await self._emit(db, "tool.result",
                             {"id": call.id, "name": call.name,
                              "output": output[:4000]})
            return output
        if call.id in self._tool_results:
            return self._tool_results[call.id]
        await self._emit(db, "tool.call",
                         {"id": call.id, "name": call.name, "args": call.args})
        try:
            await Guardrails.check_tool_call(policy, call)
            PolicyService.check_tool_allowed(policy, call.name)
        except GuardrailBlocked as exc:
            await self._emit(db, "tool.blocked",
                             {"name": call.name, "reason": str(exc)})
            return json.dumps({"error": f"blocked by guardrail: {exc}"})
        needs_approval = tools.requires_approval(call.name, policy)
        # 顺序对齐 runner.py::Runner._execute_tool：guardrail 先判（上面已
        # 过），再判是否需要审批，需要审批且 Critic 开启时先跑 Critic——
        # Critic 否决则这次调用不执行，直接返回错误，不进入审批流程。
        if needs_approval and critic_model and \
                settings.LOOP_ENGINE_CRITIC_ENABLED:
            blocked, reason = await self._run_critic(db, call, critic_model)
            if blocked:
                return json.dumps({"error": f"blocked by critic: {reason}"})
        if needs_approval:
            if not await self._request_approval(db, run, call):
                raise PermissionError(
                    f"tool rejected or expired: {call.name}")
        ctx = ToolContext(tenant_id=self.tenant_id, run_id=self.run_id,
                          session_id=f"wf-{self.run_id}", db=db,
                          emit=self._emit, usage=usage)
        output = await tools.execute(ctx, call)
        # 仅成功结果进幂等缓存；{"error":...} 不缓存以便重试
        try:
            parsed = json.loads(output)
            is_error = isinstance(parsed, dict) and \
                set(parsed.keys()) == {"error"}
        except (json.JSONDecodeError, TypeError):
            is_error = False
        if not is_error:
            self._tool_results[call.id] = output
        usage.add_tool_call(call.name)
        await self._emit(db, "tool.result",
                         {"id": call.id, "name": call.name,
                          "output": output[:4000]})
        return output

    async def _run_critic(self, db, call, model: str) -> tuple[bool, str]:
        """批次F wave-7 任务Q 子任务1：把 runner.py::Runner._run_critic 的
        判定语义搬到 workflow 侧，只复用 ``agent.engine.loop.critic`` 的纯
        函数（``CriticPrompt``/``parse_verdict``/``should_block``）——不
        import runner.py 的私有方法，因为 runner._run_critic 从
        ``self._loop_ctx`` 取 ``current agent``，workflow 这边没有那个循
        环上下文概念（每个 agent 节点各自独立、不共享跨节点的循环状态），
        改由调用方（``_execute_tool``）显式传入 ``model`` 参数。模型调用
        本身走 ``ModelRouter``，与 runner 一致；任何异常（模型不可用、超
        时、限流……）一律降级为放行，但必须显式 emit "critic.unavailable"
        （不能悄悄冒充"Critic 说 OK"，见 engine/loop/critic.py 的
        ``CriticVerdict`` 文档）。返回 ``(是否拦下, 拦下理由)``。"""
        prompt = loop_critic.CriticPrompt(
            action_name=call.name, args=dict(call.args), risk_level="high")
        verdict = loop_critic.CriticVerdict.unavailable()
        if model:
            try:
                router = ModelRouter.get()
                tenant_token = await BillingService.get_tenant_newapi_token(
                    db, self.tenant_id)
                result = await router.chat(
                    model, list(prompt.to_messages()), (),
                    tenant_id=self.tenant_id, tenant_token=tenant_token)
                verdict = loop_critic.parse_verdict(result.content)
            except Exception as exc:  # noqa: BLE001 — Critic 故障要降级放行
                log.warning("critic unavailable for workflow run=%s call=%s: %s",
                           self.run_id, call.name, exc)
                verdict = loop_critic.CriticVerdict.unavailable()

        if not verdict.available:
            await self._emit(db, "critic.unavailable", {"name": call.name})
            return False, ""
        if loop_critic.should_block(
                verdict, min_confidence=settings.LOOP_ENGINE_CRITIC_MIN_CONFIDENCE):
            objection = verdict.objection
            await self._emit(db, "critic.blocked", {
                "name": call.name, "reason": objection.reason,
                "confidence": objection.confidence})
            return True, objection.reason
        await self._emit(db, "critic.passed",
                         {"name": call.name, "critic_ran": True})
        return False, ""

    async def _execute_tools_parallel_unified(self, db, run, tools, policy,
                                              usage, calls) -> list[str]:
        """批次F wave-7 任务Q 子任务1：``_run_agent_unified`` 专用的并行
        工具执行路径，对齐 runner.py::Runner._execute_tools_parallel 的
        三段式纪律（调用方 ``_run_agent_unified`` 已经保证这批 calls 全部
        命中 PARALLEL_SAFE_TOOLS 白名单、没有一个 requires_approval，这里
        不重复判定）：

        1. 串行逐个 emit ``tool.call`` + Guardrails/Policy 检查——命中
           ``self._tool_results`` 缓存或被 guardrail 拦截的直接在这一段
           定案，不进第二段；
        2. 并发跑第一段判定为"需要真正执行"的那些 ``tools.execute``（白
           名单已保证只碰沙箱、不碰 ``db``）；
        3. 串行按调用顺序逐个补发 ``tool.result``、写回
           ``self._tool_results`` 缓存、``usage.add_tool_call``——所有碰
           ``db``/``self`` 状态的操作都留在串行段，并发段（第 2 段）绝不
           碰 ``db``，遵守 workflow.py 顶部"gather 并行节点共享同一
           AsyncSession"的纪律（``self._db_lock`` 保护的正是这条纪律，
           这里第 2 段完全不进临界区，因为它压根不碰 db）。
        """
        pending: dict[str, dict] = {}
        for call in calls:
            if call.id in self._tool_results:
                output = self._tool_results[call.id]
                await self._emit(db, "tool.result", {
                    "id": call.id, "name": call.name,
                    "output": output[:4000], "cached": True})
                pending[call.id] = {"outcome": "done", "output": output}
                continue
            await self._emit(db, "tool.call",
                             {"id": call.id, "name": call.name,
                              "args": call.args})
            try:
                await Guardrails.check_tool_call(policy, call)
                PolicyService.check_tool_allowed(policy, call.name)
            except GuardrailBlocked as exc:
                await self._emit(db, "tool.blocked",
                                 {"name": call.name, "reason": str(exc)})
                pending[call.id] = {
                    "outcome": "done",
                    "output": json.dumps(
                        {"error": f"blocked by guardrail: {exc}"})}
                continue
            pending[call.id] = {"outcome": "run", "output": None}

        to_run = [c for c in calls if pending[c.id]["outcome"] == "run"]
        if to_run:
            ctx = ToolContext(tenant_id=self.tenant_id, run_id=self.run_id,
                              session_id=f"wf-{self.run_id}", db=db,
                              emit=self._emit, usage=usage)

            async def _run_one(call):
                return await tools.execute(ctx, call)

            outputs = await asyncio.gather(*(_run_one(c) for c in to_run))
            for call, output in zip(to_run, outputs):
                pending[call.id]["output"] = output

        results = []
        for call in calls:
            entry = pending[call.id]
            output = entry["output"]
            if entry["outcome"] == "run":
                try:
                    parsed = json.loads(output)
                    is_error = isinstance(parsed, dict) and \
                        set(parsed.keys()) == {"error"}
                except (json.JSONDecodeError, TypeError):
                    is_error = False
                if not is_error:
                    self._tool_results[call.id] = output
                usage.add_tool_call(call.name)
                await self._emit(db, "tool.result",
                                 {"id": call.id, "name": call.name,
                                  "output": output[:4000]})
            results.append(output)
        return results

    async def _request_approval(self, db, run, call) -> bool:
        approval = ApprovalRequest(
            tenant_id=self.tenant_id, run_id=self.run_id,
            tool_call_id=call.id, tool_name=call.name, tool_args=call.args,
            requested_by=run.requested_by or "")
        async with self._db_lock:
            db.add(approval)
            await db.flush()
            self._pending_approval = {
                "approval_id": approval.id,
                "tool_call": {"id": call.id, "name": call.name,
                              "args": call.args}}
            run.status = "awaiting_approval"
            await db.commit()
        await self._emit(db, "approval.required",
                         {"approval_id": approval.id, "tool": call.name,
                          "args": call.args})
        key = ApprovalService._key(self.tenant_id, self.run_id, call.id)
        deadline = time.monotonic() + 3600
        approved = decided = False
        while time.monotonic() < deadline:
            await self._check_cancel()
            val = await redis_client.get(key)
            if val:
                approved, decided = json.loads(val)["approved"], True
                break
            pending = None
            async with self._db_lock:
                pending = await db.get(ApprovalRequest, approval.id)
            if pending and pending.status != ApprovalStatus.pending:
                approved = pending.status == ApprovalStatus.approved
                decided = True
                break
            await asyncio.sleep(5)
        async with self._db_lock:
            run.status = "running"
            self._pending_approval = None
            await db.commit()
        await self._emit(db, "approval.decided",
                         {"approval_id": approval.id, "approved": approved})
        return approved

    # ---------- 基础设施 ----------
    async def _emit(self, db, type_, payload):
        """``env="prod"``（三期 3A5-1a）：WorkflowEngine 与 Runner 同属生产
        执行路径——RSI self-improve 的仿真沙箱（engine/rsi/**）跑在独立的
        域实例/沙箱桥接里，不经过 WorkflowEngine（本仓没有一条
        ``WorkflowRun`` 由 sim 路径触发的调用链，见 ``WorkflowEngine.start``
        的调用点：routes_workflow.py 的 HTTP 触发 / worker.py 的队列消费 /
        agent.runtime.tools.py 的 platform.workflow.trigger 工具 / 本文件
        自身的子流程调用，全部是生产路径）。显式传参而不是依赖
        ``build_run_event`` 「未传参兜底成 prod」的隐式默认值——3A0-3 冻结
        记录明确把 `EVENT_SCHEMA_V3_ENABLED` 在生产开启的前置条件定为
        「env 有真实调用点」，见 docs/phase3/batch3A-plan.md §2.3 部署约束
        一节（与 ``Runner.emit`` 的同一处理是同一次接线，不是各自决定）。
        """
        if settings.EVENT_BUS == "kafka":
            self.seq += 1
            from thor.data.eventbus.bus import build_run_event, publish_run_event
            event = build_run_event(
                run_id=self.run_id, tenant_id=self.tenant_id, seq=self.seq,
                event_type=type_, payload=payload, env="prod")
            await publish_run_event(event)
            return
        async with self._db_lock:
            self.seq += 1
            db.add(RunEvent(tenant_id=self.tenant_id, run_id=self.run_id,
                            seq=self.seq, type=type_, payload=payload))
            await db.flush()
        legacy = json.dumps({"seq": self.seq, "type": type_,
                             "payload": payload}, ensure_ascii=False)
        await redis_client.publish(
            f"tenant:{self.tenant_id}:run:{self.run_id}:events", legacy)

    async def _persist(self, db, run, ctx):
        async with self._db_lock:
            # 新对象引用而非原地复用 ctx：_run_graph 在同一次执行内会
            # 多次调用 _persist 传入同一个（持续被原地修改的）ctx 字典；
            # 若直接 `run.context = ctx` 重复赋值同一引用，SQLAlchemy 对
            # 明文 JSON 列的脏检测在“前后是同一对象”时可能判定无变化而
            # 跳过 UPDATE，导致除首次外的后续持久化静默丢失（Saga 补偿
            # 清单等尾轮写入即会命中这个坑）。拷贝成新对象保证每次都能
            # 被正确标记为脏并落库。
            run.context = dict(ctx)
            if run.status in {"completed", "failed", "cancelled"}:
                await ExecutionWaitService.settle_workflow_child(
                    db, child_run=run)
            await db.commit()

    async def _check_cancel(self):
        if await redis_client.get(f"cancel:workflow:{self.run_id}"):
            raise RunCancelled()
