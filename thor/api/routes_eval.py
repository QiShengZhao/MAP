"""EvalRegistry API：suite CRUD / case CRUD / 触发 run / 查结果 / gate 状态
（三期批次 3B0-3，docs/phase3/batch3B-plan.md §2）。

``GET /suites/{suite_key}/regression``（三期批次 3B2-2，docs/phase3/
batch3B-plan.md §4）与 ``GET /suites/{suite_key}/divergence``（三期批次
3B2-1，同 §4）是本文件之后追加的两个新端点——只加端点，不改既有端点；
判定逻辑分别在 ``agent.intelligence.eval_registry.regression.
detect_regression`` 与 ``...divergence.detect_divergence``，本文件同
既定分工只做 HTTP 形状转换。

风格对照 ``app.api.routes_platform_ops``（鉴权 deps、``padm =
Depends(require_platform_admin)``、``tenant_id: str = ""`` 查询参数
惯例——见该文件 ``list_dead_letters``）：EvalRegistry 落在 PLATFORM 库
（``app.infra.db_bindings``），是跨租户的平台运营数据，不是某个商户
租户私有资源，所以鉴权走平台管理员而不是普通租户成员。

所有编排/组装逻辑都在 ``agent.intelligence.eval_registry.service``（含
Decider 解析、run_key 派生、``SuiteReport`` → Registry 行的回写）；这个
文件只做 HTTP 形状转换：请求体校验、把 service 抛出的
``EvalNotFoundError``/``EvalGateFrozenError``/``EvalServiceError`` 映射
成 404/409/422，把
``app.domain.eval_models.EvalRegistryError``/``ThresholdApprovalError``
映射成 400/403。

**红线（ADR-09 + 阈值审批）**：本文件不实现任何判定逻辑（判定只在
``contracts.Score.gate()``，经 service 层组装/回写，见 service 模块
docstring）；``PUT /suites/{suite_key}/threshold`` 与
``POST /suites/{suite_key}/gate/unfreeze`` 的请求体
（``ThresholdUpdateIn``/``GateUnfreezeIn``）强制要求非空
``approved_by``/``proposal_ref``——Pydantic 校验，缺失字段在到达业务逻辑
前就被 FastAPI 拒成 422，不存在能绕过 ``ThresholdApprovalCredential`` 的
路径。冻结（``POST .../gate/freeze``）不需要凭据——冻结是"让门禁更严"，
与 RSI guard 的 tighten 不对称规则同精神（收紧不需要人审，放松才需要），
这条不对称在 ``app.infra.eval_registry_repo.freeze_gate`` 与
``apply_threshold_update`` 里已经实现，本文件只是把它们各开一个端点。
"""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from thor.api.deps import AuthContext, require_platform_admin
from thor.domain.eval_models import (EvalRegistryError, EvalRegistryThreshold,
                                    ThresholdApprovalCredential,
                                    ThresholdApprovalError)
from thor_platform.db import get_db
from thor.governance import eval_registry_repo as repo
from thor.intelligence.eval_registry import service as svc
from thor.intelligence.eval_registry import regression as regr
from thor.intelligence.eval_registry import divergence as div

router = APIRouter(prefix="/v1/eval", tags=["eval-registry"])
padm = Depends(require_platform_admin)


# ---------------------------------------------------------------- 请求体

class CaseRefIn(BaseModel):
    case_key: str = Field(min_length=1, max_length=128)
    version: int = Field(..., ge=1)


class CaseIn(BaseModel):
    case_key: str = Field(min_length=1, max_length=128)
    version: int = Field(1, ge=1)
    dataset_key: str = ""
    source: str = "seed"
    domain: str = ""
    tags: list[str] = Field(default_factory=list)
    input_snapshot: dict = Field(default_factory=dict)
    assertions: list[str] = Field(default_factory=list)
    scoring_fn: str = ""
    n_repeats: int = Field(3, ge=1, le=20)


class SuiteCreateIn(BaseModel):
    suite_key: str = Field(min_length=1, max_length=128)
    domain: str = ""
    description: str = ""
    case_refs: list[CaseRefIn] = Field(..., min_length=1)


class SuiteVersionIn(BaseModel):
    description: str = ""
    case_refs: list[CaseRefIn] = Field(..., min_length=1)


class RunTriggerIn(BaseModel):
    version: int | None = None
    trigger: str = "manual"
    run_key: str | None = None
    include_held_out: bool = True
    candidate_id: str | None = None
    change_type: str | None = None


class ThresholdUpdateIn(BaseModel):
    # 审批凭据——两者非空是 ADR「gate 阈值改动唯一入口需要已批准凭据」
    # 的 HTTP 层落实：缺失即 422，业务逻辑根本不会被调用。
    approved_by: str = Field(min_length=1)
    proposal_ref: str = Field(min_length=1)
    reason: str = ""
    gate_threshold: float | None = Field(None, gt=0)
    baseline_score: float | None = None
    variance_ceiling: float | None = Field(None, ge=0)
    held_out_ratio: float | None = Field(None, ge=0, lt=1)


class GateFreezeIn(BaseModel):
    reason: str = Field(min_length=1)


class GateUnfreezeIn(BaseModel):
    approved_by: str = Field(min_length=1)
    proposal_ref: str = Field(min_length=1)
    reason: str = ""


# ---------------------------------------------------------------- 错误映射

def _raise_for_service_error(exc: svc.EvalServiceError) -> None:
    if isinstance(exc, svc.EvalNotFoundError):
        raise HTTPException(404, str(exc)) from exc
    if isinstance(exc, svc.EvalGateFrozenError):
        raise HTTPException(409, str(exc)) from exc
    raise HTTPException(422, str(exc)) from exc


# ---------------------------------------------------------------- Case

@router.post("/cases", status_code=201)
async def create_case(req: CaseIn, tenant_id: str = "",
                      auth: AuthContext = padm, db=Depends(get_db)):
    try:
        row = await svc.create_case_version(
            db, case_key=req.case_key, version=req.version,
            tenant_id=tenant_id, dataset_key=req.dataset_key,
            source=req.source, domain=req.domain, tags=req.tags,
            input_snapshot=req.input_snapshot, assertions=req.assertions,
            scoring_fn=req.scoring_fn, n_repeats=req.n_repeats)
    except svc.EvalServiceError as exc:
        _raise_for_service_error(exc)
    await db.commit()
    return svc.case_public(row)


@router.get("/cases")
async def list_cases(domain: str = "", dataset_key: str = "",
                     tenant_id: str = "", auth: AuthContext = padm,
                     db=Depends(get_db)):
    rows = await svc.list_cases(db, tenant_id=tenant_id, domain=domain,
                                dataset_key=dataset_key)
    return {"cases": [svc.case_public(r) for r in rows]}


# ---------------------------------------------------------------- Suite CRUD

@router.post("/suites", status_code=201)
async def create_suite(req: SuiteCreateIn, tenant_id: str = "",
                       auth: AuthContext = padm, db=Depends(get_db)):
    existing = await svc.suite_versions(db, suite_key=req.suite_key,
                                        tenant_id=tenant_id)
    if existing:
        raise HTTPException(
            409,
            f"suite already exists: {req.suite_key!r} "
            f"(latest v{max(r.version for r in existing)}); use "
            "POST /v1/eval/suites/{suite_key}/versions to add a version")
    try:
        suite = await repo.create_suite_version(
            db, suite_key=req.suite_key, version=1,
            case_refs=[(c.case_key, c.version) for c in req.case_refs],
            tenant_id=tenant_id, domain=req.domain,
            description=req.description, created_by=auth.user_id)
    except EvalRegistryError as exc:
        raise HTTPException(400, str(exc)) from exc
    await db.commit()
    return svc.suite_public(suite)


@router.post("/suites/{suite_key}/versions", status_code=201)
async def create_suite_version(suite_key: str, req: SuiteVersionIn,
                               tenant_id: str = "",
                               auth: AuthContext = padm, db=Depends(get_db)):
    existing = await svc.suite_versions(db, suite_key=suite_key,
                                        tenant_id=tenant_id)
    if not existing:
        raise HTTPException(404, f"suite not found: {suite_key!r}")
    next_version = max(r.version for r in existing) + 1
    try:
        suite = await repo.create_suite_version(
            db, suite_key=suite_key, version=next_version,
            case_refs=[(c.case_key, c.version) for c in req.case_refs],
            tenant_id=tenant_id, domain=existing[-1].domain,
            description=req.description, created_by=auth.user_id)
    except EvalRegistryError as exc:
        raise HTTPException(400, str(exc)) from exc
    await db.commit()
    return svc.suite_public(suite)


@router.get("/suites")
async def list_suites(domain: str = "", tenant_id: str = "",
                      auth: AuthContext = padm, db=Depends(get_db)):
    rows = await svc.list_suites(db, tenant_id=tenant_id, domain=domain)
    return {"suites": [svc.suite_public(r) for r in rows]}


@router.get("/suites/{suite_key}")
async def get_suite(suite_key: str, tenant_id: str = "",
                    auth: AuthContext = padm, db=Depends(get_db)):
    versions = await svc.suite_versions(db, suite_key=suite_key,
                                        tenant_id=tenant_id)
    if not versions:
        raise HTTPException(404, f"suite not found: {suite_key!r}")
    return {"suite_key": suite_key,
            "latest_version": versions[-1].version,
            "versions": [svc.suite_public(r) for r in versions]}


@router.get("/suites/{suite_key}/versions/{version}")
async def get_suite_version(suite_key: str, version: int,
                            tenant_id: str = "", auth: AuthContext = padm,
                            db=Depends(get_db)):
    versions = await svc.suite_versions(db, suite_key=suite_key,
                                        tenant_id=tenant_id)
    row = next((r for r in versions if r.version == version), None)
    if row is None:
        raise HTTPException(404,
                            f"suite not found: {suite_key!r} v{version}")
    return svc.suite_public(row)


# ---------------------------------------------------------------- 触发 run / 查结果

@router.post("/suites/{suite_key}/runs", status_code=201)
async def trigger_run(suite_key: str, req: RunTriggerIn,
                      tenant_id: str = "", auth: AuthContext = padm,
                      db=Depends(get_db)):
    try:
        return await svc.trigger_run(
            db, suite_key=suite_key, version=req.version,
            tenant_id=tenant_id, trigger=req.trigger, run_key=req.run_key,
            include_held_out=req.include_held_out,
            candidate_id=req.candidate_id, change_type=req.change_type)
    except svc.EvalServiceError as exc:
        _raise_for_service_error(exc)


@router.get("/suites/{suite_key}/runs")
async def list_runs(suite_key: str, tenant_id: str = "", limit: int = 50,
                    auth: AuthContext = padm, db=Depends(get_db)):
    rows = await svc.list_runs(db, suite_key=suite_key, tenant_id=tenant_id,
                               limit=limit)
    return {"runs": [svc.run_public(r) for r in rows]}


@router.get("/runs/{run_id}")
async def get_run(run_id: str, tenant_id: str = "",
                  auth: AuthContext = padm, db=Depends(get_db)):
    row = await svc.get_run(db, run_id=run_id, tenant_id=tenant_id)
    if row is None:
        raise HTTPException(404, "run not found")
    results = await svc.list_results(db, run_id=run_id, tenant_id=tenant_id)
    payload = svc.run_public(row)
    payload["results"] = [svc.result_public(r) for r in results]
    return payload


@router.get("/runs/{run_id}/results")
async def list_results(run_id: str, tenant_id: str = "",
                       auth: AuthContext = padm, db=Depends(get_db)):
    results = await svc.list_results(db, run_id=run_id, tenant_id=tenant_id)
    return {"results": [svc.result_public(r) for r in results]}


# ---------------------------------------------------------------- 回归基线检测（3B2-2）

@router.get("/suites/{suite_key}/regression")
async def suite_regression(
        suite_key: str, tenant_id: str = "",
        min_baseline_samples: int = Query(
            regr.DEFAULT_MIN_BASELINE_SAMPLES, ge=2, le=1000),
        k: float = Query(regr.DEFAULT_K, gt=0, le=10),
        auth: AuthContext = padm, db=Depends(get_db)):
    """最近一次 run 相对历史 gate 通过基线的回退判定（``agent.intelligence.
    eval_registry.regression.detect_regression``，见该模块 docstring 的
    判据/阈值说明）。三态（``regressed``/``no_regression``/``insufficient_
    baseline``）与每个率（pass_rate/visible_pass_rate/held_out_pass_rate）
    的独立判定明细都在响应体里，不折叠成一个布尔。

    404：suite 不存在，或 suite 存在但还没有任何 run（没有候选可判）。
    """
    versions = await svc.suite_versions(db, suite_key=suite_key,
                                        tenant_id=tenant_id)
    if not versions:
        raise HTTPException(404, f"suite not found: {suite_key!r}")
    latest_runs = await svc.list_runs(db, suite_key=suite_key,
                                      tenant_id=tenant_id, limit=1)
    if not latest_runs:
        raise HTTPException(404, f"no runs found for suite: {suite_key!r}")
    try:
        verdict = await regr.detect_regression(
            db, suite_key=suite_key, tenant_id=tenant_id,
            candidate_run_id=latest_runs[0].id,
            min_baseline_samples=min_baseline_samples, k=k)
    except regr.RegressionNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except regr.RegressionInputError as exc:
        raise HTTPException(422, str(exc)) from exc
    return verdict.to_dict()


# ---------------------------------------------------------------- 背离监控（3B2-1）

@router.get("/suites/{suite_key}/divergence")
async def suite_divergence(suite_key: str, tenant_id: str = "",
                           auth: AuthContext = padm, db=Depends(get_db)):
    """最近一份已落库的背离监控周报（``agent.intelligence.eval_registry.
    divergence``，见该模块 docstring 的判据/四态说明）+ 当前 gate 冻结
    状态。只读——不触发新的判定/告警/冻结（那是定时任务
    ``divergence_job.run_divergence_report_tick`` 或未来的手动触发端点
    的事，本任务只交付"查最近一次判定"这一个端点，见任务交付物 #3）。

    404：suite 不存在。suite 存在但还没有任何周报时不是 404——返回
    ``{"status": "no_report_yet"}``（``div.report_public(None)``），因为
    "suite 存在、周报还没跑到"是一个合法状态，不是"资源找不到"。
    """
    versions = await svc.suite_versions(db, suite_key=suite_key,
                                        tenant_id=tenant_id)
    if not versions:
        raise HTTPException(404, f"suite not found: {suite_key!r}")
    report = await div.latest_report(db, suite_key=suite_key,
                                     tenant_id=tenant_id)
    result = div.report_public(report)
    # 只读查询——不用 get_or_create_threshold（那个会插入一行,GET 端点
    # 不该有写副作用),与 svc.gate_status 对未配置 threshold 的既有处理
    # 同一形状（None 时报 "unconfigured"）。
    threshold_row = await db.scalar(select(EvalRegistryThreshold).where(
        EvalRegistryThreshold.tenant_id == tenant_id,
        EvalRegistryThreshold.suite_key == suite_key))
    result["gate_status"] = (threshold_row.gate_status
                             if threshold_row is not None else "unconfigured")
    result["frozen_reason"] = (threshold_row.frozen_reason
                               if threshold_row is not None else "")
    return result


# ---------------------------------------------------------------- gate 状态 / 阈值

@router.get("/suites/{suite_key}/gate")
async def gate_status(suite_key: str, tenant_id: str = "",
                      auth: AuthContext = padm, db=Depends(get_db)):
    try:
        return await svc.gate_status(db, suite_key=suite_key,
                                     tenant_id=tenant_id)
    except svc.EvalNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc


@router.put("/suites/{suite_key}/threshold")
async def update_threshold(suite_key: str, req: ThresholdUpdateIn,
                           tenant_id: str = "", auth: AuthContext = padm,
                           db=Depends(get_db)):
    threshold = await svc.get_or_create_threshold(
        db, suite_key=suite_key, tenant_id=tenant_id)
    credential = ThresholdApprovalCredential(
        approved_by=req.approved_by, proposal_ref=req.proposal_ref,
        approved_at=datetime.utcnow(), reason=req.reason)
    try:
        updated = await repo.apply_threshold_update(
            db, threshold, credential=credential,
            gate_threshold=req.gate_threshold,
            baseline_score=req.baseline_score,
            variance_ceiling=req.variance_ceiling,
            held_out_ratio=req.held_out_ratio)
    except ThresholdApprovalError as exc:
        raise HTTPException(403, str(exc)) from exc
    await db.commit()
    return svc.threshold_public(updated, suite_key)


@router.post("/suites/{suite_key}/gate/freeze")
async def freeze_gate(suite_key: str, req: GateFreezeIn, tenant_id: str = "",
                      auth: AuthContext = padm, db=Depends(get_db)):
    """冻结不需要审批凭据（收紧不需要人审）——3B2-1（背离监控，尚未实现）
    的落点：背离超阈时调这个端点。当前只提供手动/运维触发的骨架。"""
    threshold = await svc.get_or_create_threshold(
        db, suite_key=suite_key, tenant_id=tenant_id)
    updated = await repo.freeze_gate(db, threshold, reason=req.reason)
    await db.commit()
    return svc.threshold_public(updated, suite_key)


@router.post("/suites/{suite_key}/gate/unfreeze")
async def unfreeze_gate(suite_key: str, req: GateUnfreezeIn,
                        tenant_id: str = "", auth: AuthContext = padm,
                        db=Depends(get_db)):
    """解冻是"放松"，必须走与阈值改动同一条审批通路——请求体同样强制
    非空 ``approved_by``/``proposal_ref``。"""
    threshold = await svc.get_or_create_threshold(
        db, suite_key=suite_key, tenant_id=tenant_id)
    credential = ThresholdApprovalCredential(
        approved_by=req.approved_by, proposal_ref=req.proposal_ref,
        approved_at=datetime.utcnow(), reason=req.reason)
    try:
        updated = await repo.apply_threshold_update(
            db, threshold, credential=credential, unfreeze=True)
    except ThresholdApprovalError as exc:
        raise HTTPException(403, str(exc)) from exc
    await db.commit()
    return svc.threshold_public(updated, suite_key)
