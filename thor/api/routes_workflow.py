"""Workflow 编排 API：定义 CRUD + 校验 + 触发 + 运行记录。"""
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from thor.api.deps import get_auth, get_db, require_admin
from thor.domain.models import (AgentDef, WorkflowDef, WorkflowNodeRun,
                               WorkflowRun)
from thor.execution.workflow import (WorkflowEngine, WorkflowGraph,
                                   WorkflowValidationError)
from thor_platform.redis_client import redis_client
from thor.runtime.tools import ToolRegistry
from thor.scheduling.queue import RunQueue

router = APIRouter(prefix="/v1/workflows", tags=["workflows"])
runs_router = APIRouter(prefix="/v1/workflow-runs", tags=["workflows"])


class NodeDef(BaseModel):
    id: str
    name: str = ""
    type: str = "agent"  # agent / tool / condition / loop / join / approval / workflow
    agent_name: str = ""         # agent 节点引用的 AgentDef 名
    prompt: str = ""             # agent 节点 prompt 模板（{{nodeId.output.x}}）
    skills: list[str] = []       # agent 节点注入的 Skill（业务 SOP）
    mcp: bool = True             # agent 节点是否暴露租户 MCP 工具
    tool_name: str = ""          # tool 节点工具名（内置或 mcp.<server>.<tool>）
    args: dict = {}              # tool 节点参数模板
    expression: str = ""         # condition 节点表达式
    max_turns: int = 8           # agent 节点最大轮次
    retry: int = 0               # 失败重试次数
    position: dict = {}          # 画布位置 {x, y}
    # ---- loop 节点 ----
    items: str = ""              # 迭代列表表达式（如 {{trigger.items}}）
    max_iter: int = 100          # 最大迭代轮数上限
    mode: str = "serial"        # 串行(serial)/并行(parallel)展开
    timeout_sec: int = 0         # loop 总超时 / workflow 子流程等待超时秒数（0=不限）
    # ---- join 节点 ----
    source: str = ""             # 聚合来源 loop 节点 id
    aggregate: str = "list"     # 聚合方式：list/sum/avg/concat
    separator: str = ", "       # concat 拼接分隔符
    # ---- approval 节点（timeout_sec 复用：等待超时秒数，超时自动拒绝）
    title: str = ""              # 审批请求标题
    description: str = ""        # 审批请求描述
    approvers: list[str] = []    # 审批人用户 id 列表（空 = 租户管理员）
    # ---- workflow 节点（子流程协同）----
    workflow_id: str = ""        # 引用的子流程编排 id
    payload: dict = {}           # 传给子流程的 trigger payload 模板
    wait: bool = True            # True=同步等待子流程完成；False=仅异步触发


class EdgeDef(BaseModel):
    from_: str = Field(alias="from")
    to: str
    when: str | None = None      # condition 下游边：true / false
    on_error: bool = False       # 容错边：源节点失败时走该分支

    model_config = {"populate_by_name": True}


class WorkflowReq(BaseModel):
    name: str
    description: str = ""
    nodes: list[NodeDef] = []
    edges: list[EdgeDef] = []
    enabled: bool = True
    # 完成时联动：[{workflow_id, payload}]，本流程 completed 后异步触发
    on_complete: list[dict] = []
    change_reason: str = ""  # 审计：落 WorkflowVersion.change_reason


class WorkflowTriggerReq(BaseModel):
    payload: dict = {}


def _ts(value: datetime | None) -> str:
    return value.isoformat() if value else ""


def _wf_dict(wf: WorkflowDef) -> dict:
    return {
        "id": wf.id, "name": wf.name, "description": wf.description,
        "nodes": wf.nodes, "edges": wf.edges, "enabled": wf.enabled,
        "on_complete": wf.on_complete or [],
        "created_at": _ts(wf.created_at), "updated_at": _ts(wf.updated_at),
    }


async def _wf_refs(wf: WorkflowDef) -> list[str]:
    """workflow 节点 + on_complete 引用的其他编排 id 列表。"""
    refs: list[str] = []
    for node in (wf.nodes or []):
        if node.get("type") == "workflow" and node.get("workflow_id"):
            refs.append(str(node["workflow_id"]))
    for item in (wf.on_complete or []):
        if isinstance(item, dict) and item.get("workflow_id"):
            refs.append(str(item["workflow_id"]))
    return refs


async def _validate_wf_refs(db, wf: WorkflowDef) -> None:
    """workflow 引用校验：目标存在/同租户/非自身 + 引用图 DFS 环检测。"""
    for node in (wf.nodes or []):
        if node.get("type") != "workflow":
            continue
        target_id = str(node.get("workflow_id") or "")
        if not target_id:
            raise WorkflowValidationError(
                f"workflow 节点 {node.get('name')} 缺少 workflow_id")
        if target_id == wf.id:
            raise WorkflowValidationError(
                f"workflow 节点 {node.get('name')} 引用了编排自身，"
                f"会形成无限循环")
        target = await db.get(WorkflowDef, target_id)
        if not target or target.tenant_id != wf.tenant_id:
            raise WorkflowValidationError(
                f"workflow 节点 {node.get('name')} 引用的编排不存在: "
                f"{target_id}")
    for item in (wf.on_complete or []):
        if not isinstance(item, dict):
            raise WorkflowValidationError(
                "on_complete 项必须是 {workflow_id, payload} 对象")
        target_id = str(item.get("workflow_id") or "")
        if not target_id:
            continue
        if target_id == wf.id:
            raise WorkflowValidationError(
                "on_complete 联动不能指向编排自身（会形成无限循环）")
        target = await db.get(WorkflowDef, target_id)
        if not target or target.tenant_id != wf.tenant_id:
            raise WorkflowValidationError(
                f"on_complete 联动的编排不存在: {target_id}")
    # 引用图环检测：跨编排引用链（A→B→A）DFS 路径检测。
    # 仅当编排已有真实 id（create 草稿无法被其他编排引用，环不可能
    # 回到草稿自身，运行时深度限制兜底）
    if not wf.id:
        return
    path = [wf.id]
    visited = set()

    async def dfs(cur_id: str) -> None:
        # 起点直接用内存中的 wf（草稿/已修改定义），避免 db.get
        # 读回旧定义导致草稿引用被忽略
        cur = wf if cur_id == wf.id else await db.get(WorkflowDef, cur_id)
        if not cur:
            return
        refs = await _wf_refs(cur)
        for ref in refs:
            if ref == cur_id:
                continue
            if ref in path:
                idx = path.index(ref)
                raise WorkflowValidationError(
                    f"编排引用成环: {' → '.join(path[idx:] + [ref])}")
            if ref in visited:
                continue
            visited.add(ref)
            path.append(ref)
            await dfs(ref)
            path.pop()

    await dfs(wf.id)


async def _validate_nodes(wf: WorkflowDef, db) -> None:
    """结构与引用校验：Agent / 工具存在性、DAG 无环、workflow 引用与环。"""
    agents = {a.name for a in (await db.execute(select(AgentDef).where(
        AgentDef.tenant_id == wf.tenant_id))).scalars()}
    tools = set(ToolRegistry._tools.keys())
    graph = WorkflowGraph(wf.nodes or [], wf.edges or [])
    graph.validate(agents=agents, tools=tools)
    await _validate_wf_refs(db, wf)


async def _get_owned(db, model, obj_id: str, tenant_id: str):
    obj = await db.get(model, obj_id)
    if not obj or obj.tenant_id != tenant_id:
        raise HTTPException(404)
    return obj


@router.post("", status_code=201)
async def create_workflow(req: WorkflowReq, auth=Depends(require_admin),
                          db=Depends(get_db)):
    dup = await db.scalar(select(WorkflowDef).where(
        WorkflowDef.tenant_id == auth.tenant_id,
        WorkflowDef.name == req.name))
    if dup:
        raise HTTPException(409, "同名编排已存在")
    wf = WorkflowDef(
        tenant_id=auth.tenant_id, name=req.name,
        description=req.description,
        nodes=[n.model_dump() for n in req.nodes],
        edges=[e.model_dump(by_alias=True) for e in req.edges],
        enabled=req.enabled, on_complete=req.on_complete)
    try:
        await _validate_nodes(wf, db)
    except WorkflowValidationError as exc:
        raise HTTPException(422, str(exc)) from None
    db.add(wf)
    await db.commit()
    return {"id": wf.id}


@router.get("")
async def list_workflows(auth=Depends(get_auth), db=Depends(get_db)):
    rows = (await db.execute(select(WorkflowDef).where(
        WorkflowDef.tenant_id == auth.tenant_id).order_by(
        WorkflowDef.created_at.desc()))).scalars().all()
    return [_wf_dict(w) for w in rows]


@router.get("/{workflow_id}")
async def get_workflow(workflow_id: str, auth=Depends(get_auth),
                       db=Depends(get_db)):
    wf = await _get_owned(db, WorkflowDef, workflow_id, auth.tenant_id)
    return _wf_dict(wf)


@router.put("/{workflow_id}")
async def update_workflow(workflow_id: str, req: WorkflowReq,
                          auth=Depends(require_admin), db=Depends(get_db)):
    wf = await _get_owned(db, WorkflowDef, workflow_id, auth.tenant_id)
    dup = await db.scalar(select(WorkflowDef).where(
        WorkflowDef.tenant_id == auth.tenant_id,
        WorkflowDef.name == req.name,
        WorkflowDef.id != workflow_id))
    if dup:
        raise HTTPException(409, "同名编排已存在")
    wf.name = req.name
    wf.description = req.description
    wf.nodes = [n.model_dump() for n in req.nodes]
    wf.edges = [e.model_dump(by_alias=True) for e in req.edges]
    wf.enabled = req.enabled
    wf.on_complete = req.on_complete
    try:
        await _validate_nodes(wf, db)
    except WorkflowValidationError as exc:
        raise HTTPException(422, str(exc)) from None
    db.info["version_created_by"] = auth.user_id
    db.info["version_change_reason"] = req.change_reason
    await db.commit()
    return {"ok": True}


@router.delete("/{workflow_id}")
async def delete_workflow(workflow_id: str, auth=Depends(require_admin),
                          db=Depends(get_db)):
    wf = await _get_owned(db, WorkflowDef, workflow_id, auth.tenant_id)
    await db.delete(wf)
    await db.commit()
    return {"ok": True}


@router.post("/{workflow_id}/validate")
async def validate_workflow(workflow_id: str,
                            req: WorkflowReq | None = None,
                            auth=Depends(require_admin),
                            db=Depends(get_db)):
    """校验已保存定义或画布草稿（req 优先）。"""
    if req is not None:
        # 编辑已有编排时复用真实 id，使跨工作流环检测（A→B→A）生效
        existing = await db.get(WorkflowDef, workflow_id)
        draft_id = existing.id if (existing and
                                   existing.tenant_id == auth.tenant_id) \
            else None
        wf = WorkflowDef(
            id=draft_id, tenant_id=auth.tenant_id, name=req.name,
            nodes=[n.model_dump() for n in req.nodes],
            edges=[e.model_dump(by_alias=True) for e in req.edges])
    else:
        wf = await _get_owned(db, WorkflowDef, workflow_id, auth.tenant_id)
    try:
        await _validate_nodes(wf, db)
    except WorkflowValidationError as exc:
        raise HTTPException(422, str(exc))
    return {"ok": True}


@router.post("/{workflow_id}/runs", status_code=202)
async def trigger_workflow(workflow_id: str, req: WorkflowTriggerReq,
                           auth=Depends(require_admin), db=Depends(get_db)):
    """手动 / API 触发编排（入队异步执行）。"""
    wf = await _get_owned(db, WorkflowDef, workflow_id, auth.tenant_id)
    if not wf.enabled:
        raise HTTPException(422, "编排未启用")
    run = await WorkflowEngine.start(
        db, tenant_id=auth.tenant_id, workflow=wf, trigger="manual",
        payload=req.payload, requested_by=auth.user_id)
    return {"run_id": run.id}


@runs_router.get("")
async def list_workflow_runs(workflow_id: str | None = None,
                             status: str | None = None,
                             limit: int = 20, offset: int = 0,
                             auth=Depends(get_auth), db=Depends(get_db)):
    stmt = select(WorkflowRun).where(
        WorkflowRun.tenant_id == auth.tenant_id)
    if workflow_id:
        stmt = stmt.where(WorkflowRun.workflow_id == workflow_id)
    if status:
        stmt = stmt.where(WorkflowRun.status == status)
    rows = (await db.execute(stmt.order_by(
        WorkflowRun.created_at.desc()).limit(min(limit, 100))
        .offset(offset))).scalars().all()
    names: dict[str, str] = {}
    ids = {r.workflow_id for r in rows}
    if ids:
        for wf in (await db.execute(select(WorkflowDef).where(
                WorkflowDef.id.in_(ids)))).scalars():
            names[wf.id] = wf.name
    return [{
        "id": r.id, "workflow_id": r.workflow_id,
        "workflow_name": names.get(r.workflow_id, ""),
        "status": r.status, "trigger": r.trigger,
        "trigger_payload": r.trigger_payload, "error": r.error,
        "parent_run_id": r.parent_run_id,
        "started_at": _ts(r.started_at), "finished_at": _ts(r.finished_at),
        "created_at": _ts(r.created_at),
    } for r in rows]


@runs_router.get("/{run_id}")
async def get_workflow_run(run_id: str, auth=Depends(get_auth),
                           db=Depends(get_db)):
    run = await db.scalar(select(WorkflowRun).where(
        WorkflowRun.id == run_id,
        WorkflowRun.tenant_id == auth.tenant_id))
    if not run:
        raise HTTPException(404)
    nodes = (await db.execute(select(WorkflowNodeRun).where(
        WorkflowNodeRun.run_id == run_id).order_by(
        WorkflowNodeRun.started_at))).scalars().all()
    wf = await db.get(WorkflowDef, run.workflow_id)
    return {
        "id": run.id, "workflow_id": run.workflow_id,
        "workflow_name": wf.name if wf else "",
        "status": run.status, "trigger": run.trigger,
        "trigger_payload": run.trigger_payload,
        "context": run.context, "error": run.error,
        "requested_by": run.requested_by,
        "parent_run_id": run.parent_run_id,
        "parent_node_id": run.parent_node_id,
        "started_at": _ts(run.started_at),
        "finished_at": _ts(run.finished_at),
        "created_at": _ts(run.created_at),
        "nodes": [{
            "node_id": n.node_id, "node_name": n.node_name,
            "node_type": n.node_type, "status": n.status,
            "input": n.input, "output": n.output,
            "attempts": n.attempts, "iter": n.iter,
            "error": n.error,
            "started_at": _ts(n.started_at),
            "finished_at": _ts(n.finished_at),
        } for n in nodes],
    }


@runs_router.post("/{run_id}/cancel")
async def cancel_workflow_run(run_id: str, auth=Depends(require_admin),
                              db=Depends(get_db)):
    run = await db.scalar(select(WorkflowRun).where(
        WorkflowRun.id == run_id,
        WorkflowRun.tenant_id == auth.tenant_id))
    if not run:
        raise HTTPException(404)
    if run.status not in ("queued", "running", "awaiting_approval"):
        raise HTTPException(422, f"cannot cancel status: {run.status}")
    await redis_client.set(f"cancel:workflow:{run_id}", "1", ex=3600)
    return {"ok": True}


@runs_router.post("/{run_id}/resume")
async def resume_workflow_run(run_id: str, auth=Depends(require_admin),
                              db=Depends(get_db)):
    """失败/取消后从已完成节点续跑。"""
    run = await db.scalar(select(WorkflowRun).where(
        WorkflowRun.id == run_id,
        WorkflowRun.tenant_id == auth.tenant_id))
    if not run:
        raise HTTPException(404)
    if run.status not in ("failed", "cancelled"):
        raise HTTPException(422, f"cannot resume status: {run.status}")
    await redis_client.delete(f"cancel:workflow:{run_id}")
    run.status = "queued"
    await db.commit()
    await RunQueue.enqueue(auth.tenant_id, run.id, kind="workflow",
                           resume=True, manual_resume=True)
    return {"ok": True}
