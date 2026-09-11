"""DEPRECATED（三期 3C6-1）：旧世界的运行时工具注册表。

新工具一律进统一注册表（``agent/engine/registry.py`` 的契约 +
``backend/app/packs/`` 的声明/装配，平台工具声明在
``backend/app/packs/platform/tools.py``），**不要再往本模块加
``@ToolRegistry.register``**。

本模块暂不删除，原因都是实打实的存量依赖，不是舍不得：

- 生产 Runner（``agent/execution/runner.py``）与 workflow 引擎
  （``agent/execution/workflow.py``）默认仍消费本表——双态切换入口在
  ``agent/execution/tool_registry_bridge.py``（``MAP_TOOL_REGISTRY_UNIFIED``），
  切换决策归审查侧，影子对比见 ``tests/test_registry_shadow_compare.py``。
- 统一注册表的平台执行体就是本模块的 handler **本体**（同一函数对象委托，
  见 ``packs/assembly.py::_platform_handlers``）——删了本模块，统一注册表
  的执行体也就没了；执行体的真正搬家是切换尘埃落定之后的独立步骤。
- 大量存量测试直接 import 本模块 / 操作 ``ToolRegistry._tools``；历史上
  「看似没人用就删/改」出过静默翻车（test_shop_i18n 一类的坑在前），
  下线必须等 grep 证明只剩 Deprecated 标记处引用（三期批次 3C 出口
  验收第 4 条），不靠猜。
"""
import asyncio
import json, shlex
from dataclasses import dataclass
from typing import Callable, Awaitable
from agent.llm_runtime.sandbox import SandboxManager
from agent.platform_services.artifact_service import ArtifactService
from agent.memory.service import MemoryService
# WorkflowDef/WorkflowEngine 故意不在模块顶层导入：agent.execution.workflow
# 反向导入 agent.runtime.tools（ToolContext/ToolRegistry），顶层互相导入
# 会成环。批次 F 的两个 workflow 工具在调用时才 lazy import（同 assembly.py
# 装配统一注册表时对本模块的处理方式）。

@dataclass
class ToolContext:
    tenant_id: str
    run_id: str
    session_id: str
    db: object
    emit: Callable[..., Awaitable]
    usage: object
    workspace_id: str = ""
    user_id: str = ""
    application_id: str = ""

class ToolDef:
    def __init__(self, name, schema, handler, high_risk=False):
        self.name, self.schema, self.handler = name, schema, handler
        self.high_risk = high_risk

class ToolRegistry:
    _tools: dict = {}

    @classmethod
    def register(cls, name, description, parameters, high_risk=False):
        def deco(fn):
            cls._tools[name] = ToolDef(
                name, {"name": name, "description": description,
                       "parameters": parameters}, fn, high_risk)
            return fn
        return deco

    @classmethod
    def for_tenant(cls, policy):
        inst = cls.__new__(cls)
        allowed = set(policy.allowed_tools or [])
        inst.tools = {n: t for n, t in cls._tools.items()
                      if not allowed or n in allowed}
        return inst

    def schemas(self, only=None):
        # None = 未限定（策略白名单内的全部工具）
        # [] = 显式限定为空（agent 未配置工具 → 不暴露任何工具）
        if only is None:
            items = self.tools.values()
        else:
            items = [t for n, t in self.tools.items() if n in only]
        return [{"type": "function", "function": t.schema} for t in items]

    def requires_approval(self, name, policy):
        t = self.tools.get(name)
        if not t:
            return False
        return t.high_risk or name in (policy.approval_required_tools or [])

    async def execute(self, ctx, call):
        t = self.tools.get(call.name)
        if not t:
            return json.dumps({"error": f"unknown tool: {call.name}"})
        try:
            out = await t.handler(ctx, **call.args)
            return out if isinstance(out, str) else json.dumps(
                out, ensure_ascii=False)
        except TypeError as e:
            return json.dumps({"error": f"bad arguments: {e}"})
        except Exception as e:
            return json.dumps({"error": str(e)})

# ============ 内置工具 ============

@ToolRegistry.register("run_command",
    "Run a shell command inside the isolated sandbox. CWD is /workspace.",
    {"type": "object", "properties": {
        "command": {"type": "string"},
        "timeout": {"type": "integer", "default": 120}},
     "required": ["command"]})
async def run_command(ctx, command, timeout=120):
    sbx = await SandboxManager.get_or_create(ctx.tenant_id, ctx.session_id)
    return await sbx.exec(command, timeout=timeout)

@ToolRegistry.register("write_file",
    "Write a text file inside the sandbox /workspace.",
    {"type": "object", "properties": {
        "path": {"type": "string"}, "content": {"type": "string"}},
     "required": ["path", "content"]})
async def write_file(ctx, path, content):
    sbx = await SandboxManager.get_or_create(ctx.tenant_id, ctx.session_id)
    await sbx.write_file(path, content)
    return {"ok": True, "path": path}

@ToolRegistry.register("read_file",
    "Read a text file from the sandbox /workspace.",
    {"type": "object", "properties": {"path": {"type": "string"}},
     "required": ["path"]})
async def read_file(ctx, path):
    sbx = await SandboxManager.get_or_create(ctx.tenant_id, ctx.session_id)
    return await sbx.read_file(path)

@ToolRegistry.register("save_artifact",
    "Persist a sandbox file as a downloadable artifact.",
    {"type": "object", "properties": {
        "path": {"type": "string"}, "name": {"type": "string"},
        "mime_type": {"type": "string", "default": "application/octet-stream"}},
     "required": ["path", "name"]})
async def save_artifact(ctx, path, name, mime_type="application/octet-stream"):
    sbx = await SandboxManager.get_or_create(ctx.tenant_id, ctx.session_id)
    data = await sbx.read_file_bytes(path)
    artifact = await ArtifactService.save(
        ctx.db, ctx.tenant_id, ctx.run_id, ctx.session_id,
        name=name, data=data, mime=mime_type)
    await ctx.emit(ctx.db, "artifact.created",
                   {"artifact_id": artifact.id, "name": name,
                    "size": len(data)})
    return {"ok": True, "artifact_id": artifact.id, "size": len(data)}

@ToolRegistry.register("memory_search",
    "Search shared long-term memory visible to this workspace/session.",
    {"type": "object", "properties": {
        "query": {"type": "string"},
        "scope": {"type": "string", "enum": ["user", "workspace", "session", "run"]},
        "limit": {"type": "integer", "default": 8}},
     "required": ["query"]})
async def memory_search(ctx, query, scope=None, limit=8):
    rows = await MemoryService.search(
        ctx.db,
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id or None,
        session_id=ctx.session_id,
        run_id=ctx.run_id,
        user_id=ctx.user_id or None,
        query=query,
        scope=scope,
        limit=limit,
    )
    return [{"id": r.id, "scope": r.scope, "kind": r.kind,
             "title": r.title, "content": r.content,
             "confidence": r.confidence} for r in rows]

@ToolRegistry.register("memory_write",
    "Write durable memory for future agent runs.",
    {"type": "object", "properties": {
        "scope": {"type": "string", "enum": ["user", "workspace", "session", "run"]},
        "kind": {"type": "string", "enum": ["fact", "preference", "decision", "task", "summary", "note"]},
        "title": {"type": "string"},
        "content": {"type": "string"},
        "confidence": {"type": "number", "default": 0.6}},
     "required": ["scope", "kind", "title", "content"]})
async def memory_write(ctx, scope, kind, title, content, confidence=0.6):
    item = await MemoryService.write(
        ctx.db,
        tenant_id=ctx.tenant_id,
        workspace_id=ctx.workspace_id or None,
        session_id=ctx.session_id if scope in ("session", "run") else None,
        run_id=ctx.run_id if scope == "run" else None,
        user_id=ctx.user_id or None,
        scope=scope,
        kind=kind,
        title=title,
        content=content,
        source_type="tool",
        source_id=ctx.run_id,
        confidence=confidence,
    )
    await ctx.db.flush()
    return {"ok": True, "id": item.id, "title": item.title}

@ToolRegistry.register("memory_update",
    "Update a visible memory item by id.",
    {"type": "object", "properties": {
        "memory_id": {"type": "string"},
        "title": {"type": "string"},
        "content": {"type": "string"},
        "confidence": {"type": "number"},
        "pinned": {"type": "boolean"}},
     "required": ["memory_id"]})
async def memory_update(ctx, memory_id, title=None, content=None,
                        confidence=None, pinned=None):
    item = await MemoryService.get_visible(
        ctx.db, tenant_id=ctx.tenant_id, memory_id=memory_id,
        workspace_id=ctx.workspace_id or None, session_id=ctx.session_id,
        run_id=ctx.run_id, user_id=ctx.user_id or None)
    if not item:
        return {"ok": False, "error": "memory not found"}
    await MemoryService.update(ctx.db, item, title=title, content=content,
                               confidence=confidence, pinned=pinned)
    return {"ok": True, "id": item.id, "title": item.title}

@ToolRegistry.register("memory_forget",
    "Soft-delete a visible memory item by id.",
    {"type": "object", "properties": {"memory_id": {"type": "string"}},
     "required": ["memory_id"]})
async def memory_forget(ctx, memory_id):
    ok = await MemoryService.forget(
        ctx.db, tenant_id=ctx.tenant_id, memory_id=memory_id,
        workspace_id=ctx.workspace_id or None, session_id=ctx.session_id,
        run_id=ctx.run_id, user_id=ctx.user_id or None)
    return {"ok": ok}

@ToolRegistry.register("web_fetch",
    "Fetch a URL via sandbox and return text content.",
    {"type": "object", "properties": {"url": {"type": "string"}},
     "required": ["url"]})
async def web_fetch(ctx, url):
    sbx = await SandboxManager.get_or_create(ctx.tenant_id, ctx.session_id)
    return await sbx.exec(
        f"curl -sL --max-time 30 {json.dumps(url)} | head -c 20000")

@ToolRegistry.register("browser_visit",
    "Open URL in headless browser, return rendered DOM text.",
    {"type": "object", "properties": {"url": {"type": "string"}},
     "required": ["url"]})
async def browser_visit(ctx, url):
    sbx = await SandboxManager.get_or_create(ctx.tenant_id, ctx.session_id)
    return await sbx.exec(
        f"chromium --headless=new --no-sandbox --disable-gpu "
        f"--dump-dom {json.dumps(url)} 2>/dev/null | head -c 15000",
        timeout=60, container="browser")

@ToolRegistry.register("browser_screenshot",
    "Screenshot a URL; saved to /workspace/artifacts (auto-uploaded).",
    {"type": "object", "properties": {
        "url": {"type": "string"}, "name": {"type": "string"}},
     "required": ["url", "name"]})
async def browser_screenshot(ctx, url, name):
    sbx = await SandboxManager.get_or_create(ctx.tenant_id, ctx.session_id)
    out = await sbx.exec(
        f"mkdir -p /workspace/artifacts && "
        f"chromium --headless=new --no-sandbox --disable-gpu "
        f"--screenshot=/workspace/artifacts/{shlex.quote(name)}.png "
        f"--window-size=1280,800 {json.dumps(url)} 2>&1",
        timeout=60, container="browser")
    return {"ok": True, "saved": f"artifacts/{name}.png", "log": out[-500:]}

@ToolRegistry.register("deploy_to_production",
    "Deploy a service to production. HIGH RISK - requires approval.",
    {"type": "object", "properties": {
        "service": {"type": "string"}, "version": {"type": "string"}},
     "required": ["service", "version"]},
    high_risk=True)
async def deploy_to_production(ctx, service, version):
    return {"ok": True, "service": service, "version": version,
            "message": "deployment triggered"}

# ============ 批次 F：agent→图方向（agent 的工具可以是一张图） ============

_TRIGGER_MAX_DEPTH = 3
_TRIGGER_WAIT_POLL_S = 1.0
_TRIGGER_WAIT_TIMEOUT_S = 300
_TRIGGER_TERMINAL_STATUSES = {"completed", "failed", "cancelled"}

@ToolRegistry.register("trigger_workflow",
    "Trigger a workflow run from inside an agent (agent-as-orchestrator "
    "direction: an agent's tool can itself be a graph). wait=False returns "
    "immediately with the queued run id/status; wait=True polls until the "
    "run reaches a terminal state or a timeout, then returns the run's "
    "output context. HIGH RISK - requires approval; preview with "
    "workflow_preview first.",
    {"type": "object", "properties": {
        "workflow_id": {"type": "string"},
        "inputs": {"type": "object", "default": {}},
        "wait": {"type": "boolean", "default": False}},
     "required": ["workflow_id"]},
    high_risk=True)
async def trigger_workflow(ctx, workflow_id, inputs=None, wait=False):
    from agent.domain.models import WorkflowDef
    from agent.execution.workflow import WorkflowEngine

    inputs = dict(inputs or {})

    # 防递归炸弹（临时护栏，非图级治理）：一个被 trigger_workflow 触发的
    # workflow 里的 agent 节点又调 trigger_workflow，会无限套娃。这里唯一
    # 能看到的深度信号是调用方自己在 inputs 里透传的 __trigger_depth__——
    # ToolContext 本身不携带"当前 agent 运行是否是某个 workflow 触发链的
    # 一环"这层信息，所以只能从 inputs 继承 +1，挡住最朴素的直接套娃。
    # 真正的图级递归/环检测是下阶段动态图治理的事（另见
    # WorkflowEngine.MAX_WORKFLOW_DEPTH，那是 workflow 节点同步子流程的
    # 运行期深度限制，与本工具触发的异步 run 是两条独立的深度账本）。
    depth = int(inputs.get("__trigger_depth__", 0)) + 1
    if depth > _TRIGGER_MAX_DEPTH:
        return {"error": f"trigger depth {depth} exceeds max "
                          f"{_TRIGGER_MAX_DEPTH}; refusing to trigger "
                          "workflow (recursion guard)"}
    inputs["__trigger_depth__"] = depth

    wf = await ctx.db.get(WorkflowDef, workflow_id)
    if not wf or wf.tenant_id != ctx.tenant_id:
        return {"error": f"workflow {workflow_id} not found in this tenant"}
    if not wf.enabled:
        return {"error": f"workflow {workflow_id} is disabled"}

    run = await WorkflowEngine.start(
        ctx.db, tenant_id=ctx.tenant_id, workflow=wf, trigger="agent",
        payload=inputs, requested_by=ctx.user_id or "")

    if not wait:
        return {"run_id": run.id, "status": run.status}

    elapsed = 0.0
    while elapsed < _TRIGGER_WAIT_TIMEOUT_S:
        await asyncio.sleep(_TRIGGER_WAIT_POLL_S)
        elapsed += _TRIGGER_WAIT_POLL_S
        await ctx.db.refresh(run)
        if run.status in _TRIGGER_TERMINAL_STATUSES:
            return {"run_id": run.id, "status": run.status,
                    "output": run.context}
    # 超时：返回当前状态而不是抛异常——调用方（LLM）可以拿 run_id 自行
    # 之后再查，不应该因为轮询超时就丢掉已经入队/在跑的 run。
    return {"run_id": run.id, "status": run.status, "output": run.context}

@ToolRegistry.register("workflow_preview",
    "Preview a workflow's graph structure and node risk summary before "
    "triggering it. Read-only.",
    {"type": "object", "properties": {"workflow_id": {"type": "string"}},
     "required": ["workflow_id"]})
async def workflow_preview(ctx, workflow_id):
    from agent.domain.models import WorkflowDef

    wf = await ctx.db.get(WorkflowDef, workflow_id)
    if not wf or wf.tenant_id != ctx.tenant_id:
        return {"error": f"workflow {workflow_id} not found in this tenant"}
    nodes = wf.nodes or []
    edges = wf.edges or []
    node_types: dict[str, int] = {}
    for n in nodes:
        t = str(n.get("type", "agent"))
        node_types[t] = node_types.get(t, 0) + 1
    return {
        "workflow_id": wf.id, "name": wf.name, "enabled": wf.enabled,
        "node_count": len(nodes), "edge_count": len(edges),
        "node_types": node_types,
        "risk_summary": {
            "has_agent_nodes": any(str(n.get("type", "")) == "agent"
                                   for n in nodes),
            "has_nested_workflow_nodes": any(
                str(n.get("type", "")) == "workflow" for n in nodes),
            "note": "a workflow can execute arbitrary agent/tool/nested-"
                    "workflow nodes; full downstream effect is not "
                    "statically knowable from this graph alone",
        },
    }
