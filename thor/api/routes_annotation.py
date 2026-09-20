"""标注任务 API：创建/列表/领取/提交/过期回收（三期批次 3B5-1，
docs/phase3/batch3B-plan.md §7）。

风格对照 ``app.api.routes_eval``（鉴权 deps、``padm =
Depends(require_platform_admin)``、``tenant_id: str = ""`` 查询参数惯例）：
标注任务落在 PLATFORM 库，与 EvalRegistry 同属跨租户平台运营数据（标注
员是平台侧人力，不是租户自己的成员），所以整条路由与 ``routes_eval`` 一样
全部鉴权走平台管理员，不区分"创建者用平台管理员、领取/提交用普通租户
角色"两套权限——本仓库目前没有独立的"标注员"角色，与其新造一个不完整
的权限维度，不如复用已有的 ``require_platform_admin``，与 EvalRegistry
API 的既定先例保持一致。

编排/持久化全在 ``app.infra.annotation_repo``（domain 层放 ORM，infra 层放
会话相关的状态机 CAS 更新 + 提交联动，见该模块 docstring）；本文件只做
HTTP 形状转换：请求体校验、把 repo 抛出的
``AnnotationNotFoundError``/``AnnotationConflictError``/
``AnnotationForbiddenError``/``AnnotationValidationError`` 映射成
404/409/403/422。
"""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from thor.api.deps import AuthContext, require_platform_admin
from thor.domain.annotation_models import DEFAULT_CLAIM_TTL_SECONDS, TASK_TYPES
from thor.domain.eval_models import EvalRegistryResult
from thor.governance import annotation_repo as repo
from thor_platform.db import get_db

router = APIRouter(prefix="/v1/annotation", tags=["annotation"])
padm = Depends(require_platform_admin)


# ---------------------------------------------------------------- 请求体

class TaskCreateIn(BaseModel):
    task_type: str = Field(min_length=1, max_length=24)
    run_id: str | None = None
    case_id: str | None = None
    decision_id: str | None = None
    instructions: str = ""
    claim_ttl_seconds: int = Field(DEFAULT_CLAIM_TTL_SECONDS, ge=1)
    consent_scope: str = "none"
    source: str = "human_annotation"


class TaskSubmitIn(BaseModel):
    payload: dict = Field(default_factory=dict)


class ReclaimIn(BaseModel):
    stale_after_seconds: int | None = Field(None, ge=0)


# ---------------------------------------------------------------- 公开表示（联动结果）

def _eval_result_public(row: EvalRegistryResult) -> dict:
    """``EvalRegistryResult`` 行的最小 HTTP 表示——与
    ``agent.intelligence.eval_registry.service.result_public`` 字段同形，
    但这里不导入 ``agent.intelligence``（本任务边界只允许消费其
    ``persist_result``，不引入对该子包其余部分的耦合），独立维护一份，
    见 ``app.infra.annotation_repo`` 模块 docstring「提交联动口径」一节。
    """
    return {
        "id": row.id, "run_id": row.run_id, "case_id": row.case_id,
        "evaluator_id": row.evaluator_id, "held_out": row.held_out,
        "passed": row.passed, "soft_score": row.soft_score,
        "compliance": row.compliance,
        "approval_correct": row.approval_correct,
        "attribution_valid": row.attribution_valid,
        "self_consistency": row.self_consistency,
        "action_efficiency": row.action_efficiency,
        "cost_tokens": row.cost_tokens, "variance": row.variance,
        "historical_agreement": row.historical_agreement,
        "violated_assertions": list(row.violated_assertions or []),
        "evidence": dict(row.evidence or {}),
    }


# ---------------------------------------------------------------- 错误映射

def _raise(exc: Exception) -> None:
    if isinstance(exc, repo.AnnotationNotFoundError):
        raise HTTPException(404, str(exc)) from exc
    if isinstance(exc, repo.AnnotationConflictError):
        raise HTTPException(409, str(exc)) from exc
    if isinstance(exc, repo.AnnotationForbiddenError):
        raise HTTPException(403, str(exc)) from exc
    if isinstance(exc, repo.AnnotationValidationError):
        raise HTTPException(422, str(exc)) from exc
    raise HTTPException(422, str(exc)) from exc


# ---------------------------------------------------------------- 创建 / 列表

@router.post("/tasks", status_code=201)
async def create_task(req: TaskCreateIn, tenant_id: str = "",
                      auth: AuthContext = padm, db=Depends(get_db)):
    if req.task_type not in TASK_TYPES:
        raise HTTPException(
            422, f"unknown task_type: {req.task_type!r}; must be one of "
            f"{TASK_TYPES}")
    try:
        task = await repo.create_task(
            db, tenant_id=tenant_id, task_type=req.task_type,
            run_id=req.run_id, case_id=req.case_id,
            decision_id=req.decision_id, instructions=req.instructions,
            claim_ttl_seconds=req.claim_ttl_seconds,
            consent_scope=req.consent_scope, source=req.source,
            created_by=auth.user_id)
    except repo.AnnotationValidationError as exc:
        raise HTTPException(422, str(exc)) from exc
    await db.commit()
    return repo.task_public(task)


@router.get("/tasks")
async def list_tasks(status: str = "", task_type: str = "",
                     tenant_id: str = "", auth: AuthContext = padm,
                     db=Depends(get_db)):
    rows = await repo.list_tasks(db, tenant_id=tenant_id, status=status or None,
                                 task_type=task_type or None)
    return {"tasks": [repo.task_public(r) for r in rows]}


@router.get("/tasks/{task_id}")
async def get_task(task_id: str, tenant_id: str = "",
                   auth: AuthContext = padm, db=Depends(get_db)):
    row = await repo.get_task(db, task_id=task_id, tenant_id=tenant_id)
    if row is None:
        raise HTTPException(404, f"annotation task not found: {task_id!r}")
    return repo.task_public(row)


# ---------------------------------------------------------------- 领取 / 提交

@router.post("/tasks/{task_id}/claim")
async def claim_task(task_id: str, tenant_id: str = "",
                     auth: AuthContext = padm, db=Depends(get_db)):
    try:
        task = await repo.claim_task(
            db, task_id=task_id, tenant_id=tenant_id, claimed_by=auth.user_id)
    except (repo.AnnotationNotFoundError, repo.AnnotationConflictError) as exc:
        _raise(exc)
    await db.commit()
    return repo.task_public(task)


@router.post("/tasks/{task_id}/submit")
async def submit_task(task_id: str, req: TaskSubmitIn, tenant_id: str = "",
                      auth: AuthContext = padm, db=Depends(get_db)):
    try:
        task, eval_result = await repo.submit_task(
            db, task_id=task_id, tenant_id=tenant_id,
            submitted_by=auth.user_id, payload=req.payload)
    except (repo.AnnotationNotFoundError, repo.AnnotationConflictError,
           repo.AnnotationForbiddenError,
           repo.AnnotationValidationError) as exc:
        _raise(exc)
    await db.commit()
    result = repo.task_public(task)
    result["eval_result"] = (_eval_result_public(eval_result)
                             if eval_result is not None else None)
    return result


# ---------------------------------------------------------------- 过期回收

@router.post("/tasks/reclaim-expired")
async def reclaim_expired(req: ReclaimIn, tenant_id: str = "",
                          auth: AuthContext = padm, db=Depends(get_db)):
    rows = await repo.reclaim_expired(
        db, tenant_id=tenant_id, stale_after_seconds=req.stale_after_seconds)
    await db.commit()
    return {"expired": [repo.task_public(r) for r in rows], "count": len(rows)}
