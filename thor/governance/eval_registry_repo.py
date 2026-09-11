"""EvalRegistry（``app.domain.eval_models``）的持久化操作面（3B0-1）。

配对关系与 ``app.infra.rsi_deployment_repo`` 之于 ``app.domain.
rsi_models`` 相同：domain 侧只放 ORM 定义，会话相关的操作放这里。三个
函数分别落实 batch3B-plan.md §2「TASK 3B0-1 §47 要点」里点名要 Tests
First 的三条持久层行为（第四条"suite 引用不存在的 case 版本"由
``create_suite_version`` 一并覆盖）：

1. ``persist_run``/``persist_result``——run 结果落库幂等。
2. ``create_suite_version``——构造期校验 case 版本引用是否存在。
3. ``apply_threshold_update``——gate 阈值变更的唯一入口，强制要求
   ``ThresholdApprovalCredential``。

不接线到 ``agent.engine.eval.*``：本模块只接收/返回原始值（str/float/
bool/dict/list），不导入、不依赖 ``agent.engine.contracts`` 里的任何类型
——engine/ 与 domain+infra/ 在这个仓库里是两条互不 import 的边界（见
``app.domain.eval_models`` 模块 docstring），把 Registry 行组装成
``contracts.EvalSuite``/``Score`` 喂给 ``Score.gate()``，或反过来把
``SuiteReport`` 拆成一次次 ``persist_result`` 调用，是 3B0-3（Eval API，
不在本任务范围）的接线工作。
"""
from __future__ import annotations

from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from thor.domain.eval_models import (EvalRegistryCase,
                                    EvalRegistryDivergenceReport,
                                    EvalRegistryError, EvalRegistryEvaluator,
                                    EvalRegistryResult,
                                    EvalRegistryRun, EvalRegistrySuite,
                                    EvalRegistryThreshold,
                                    ThresholdApprovalCredential,
                                    ThresholdApprovalError)
from thor.domain.models import now


async def create_suite_version(
        session: AsyncSession, *, suite_key: str, version: int,
        case_refs: list[tuple[str, int]], tenant_id: str = "",
        domain: str = "", description: str = "",
        created_by: str = "") -> EvalRegistrySuite:
    """新建一个 suite 版本行（append-only，见 ``EvalRegistrySuite`` 文档）。

    ``case_refs`` 里每个 ``(case_key, version)`` 必须在
    ``eval_registry_cases`` 里已存在——这里在写入 suite 版本**之前**
    一次性查完，任一缺失立即 ``EvalRegistryError``，不新建任何行；不是
    留到运行期 ``run_suite`` 遍历 case 时悄悄跳过（那样会把"eval 集
    缩水了"伪装成"eval 集本来就这么小"）。
    """
    missing: list[tuple[str, int]] = []
    for case_key, case_version in case_refs:
        stmt = select(EvalRegistryCase.id).where(
            EvalRegistryCase.tenant_id == tenant_id,
            EvalRegistryCase.case_key == case_key,
            EvalRegistryCase.version == case_version)
        found = (await session.execute(stmt)).first()
        if found is None:
            missing.append((case_key, case_version))
    if missing:
        raise EvalRegistryError(
            f"suite {suite_key!r} v{version} references case versions that "
            f"do not exist in eval_registry_cases: {missing}")

    suite = EvalRegistrySuite(
        tenant_id=tenant_id, suite_key=suite_key, version=version,
        domain=domain, description=description,
        case_refs=[{"case_key": k, "version": v} for k, v in case_refs],
        created_by=created_by)
    session.add(suite)
    await session.flush()
    return suite


async def create_evaluator_version(
        session: AsyncSession, *, evaluator_key: str, kind: str,
        config: dict, tenant_id: str = "", description: str = "",
        status: str = "active") -> EvalRegistryEvaluator:
    """新建一个 evaluator 版本行（append-only,与 ``create_suite_version``
    同一纪律:同 ``(tenant_id, evaluator_key)`` 下版本号自动递增,**永远
    新增,不原地改**——这里没有"配置没变就复用旧版本行"的去重逻辑,
    调用方（3B1-3 的 judge 注册 helper）每次调用都会拿到一个新版本行,
    "换 judge 模型 = 新 EvaluatorVersion 行"（batch3B-plan.md §5 风险表)
    这条约束由此在持久层物理落实,不依赖上层"记得调用前先比较一下"。
    """
    stmt = select(func.max(EvalRegistryEvaluator.version)).where(
        EvalRegistryEvaluator.tenant_id == tenant_id,
        EvalRegistryEvaluator.evaluator_key == evaluator_key)
    max_version = (await session.execute(stmt)).scalar_one_or_none() or 0

    row = EvalRegistryEvaluator(
        tenant_id=tenant_id, evaluator_key=evaluator_key,
        version=max_version + 1, kind=kind, config=config,
        description=description, status=status)
    session.add(row)
    await session.flush()
    return row


async def persist_run(
        session: AsyncSession, *, suite_id: str, run_key: str,
        tenant_id: str = "", trigger: str = "",
        change_type: str | None = None, candidate_id: str | None = None,
        include_held_out: bool = True, gate_passed: bool | None = None,
        pass_rate: float | None = None,
        visible_pass_rate: float | None = None,
        held_out_pass_rate: float | None = None,
        started_at: datetime | None = None,
        completed_at: datetime | None = None) -> EvalRegistryRun:
    """幂等落库一次 run 头。

    同一 ``(tenant_id, run_key)`` 重复调用返回既有行并原地更新汇总字段，
    不新增行——同一个 run 的结果被重复上报（重试/补跑同一批次）不应该
    在 Registry 里长出第二条 run 记录。``run_key`` 的构造（如何保证同一
    次真实执行产生同一个 key）由调用方负责，本函数只负责"给定同一个
    key 就不重复插入"这条幂等保证。
    """
    stmt = select(EvalRegistryRun).where(
        EvalRegistryRun.tenant_id == tenant_id,
        EvalRegistryRun.run_key == run_key)
    existing = (await session.execute(stmt)).scalar_one_or_none()
    if existing is not None:
        existing.gate_passed = gate_passed
        existing.pass_rate = pass_rate
        existing.visible_pass_rate = visible_pass_rate
        existing.held_out_pass_rate = held_out_pass_rate
        existing.completed_at = completed_at
        await session.flush()
        return existing

    run = EvalRegistryRun(
        tenant_id=tenant_id, suite_id=suite_id, run_key=run_key,
        trigger=trigger, change_type=change_type, candidate_id=candidate_id,
        include_held_out=include_held_out, gate_passed=gate_passed,
        pass_rate=pass_rate, visible_pass_rate=visible_pass_rate,
        held_out_pass_rate=held_out_pass_rate,
        started_at=started_at or now(), completed_at=completed_at)
    session.add(run)
    await session.flush()
    return run


async def persist_result(
        session: AsyncSession, *, run_id: str, case_id: str,
        tenant_id: str = "", held_out: bool = False, passed: bool = False,
        soft_score: float = 0.0, compliance: bool = True,
        approval_correct: bool = True, attribution_valid: bool = True,
        self_consistency: float = 0.0, action_efficiency: float = 0.0,
        cost_tokens: int = 0, variance: float = 0.0,
        historical_agreement: float = 0.0,
        violated_assertions: list[str] | None = None,
        evidence: dict | None = None,
        evaluator_id: str | None = None) -> EvalRegistryResult:
    """幂等落库一条 case 结果。

    同一 ``(run_id, case_id)`` 重复调用是原地更新，不新增行——同一 run
    的同一 case 结果只应该有一行，重复落库（比如上层重试）不能让
    pass_rate 之类的聚合统计被重复计数污染。
    """
    stmt = select(EvalRegistryResult).where(
        EvalRegistryResult.run_id == run_id,
        EvalRegistryResult.case_id == case_id)
    existing = (await session.execute(stmt)).scalar_one_or_none()
    fields = dict(
        held_out=held_out, passed=passed, soft_score=soft_score,
        compliance=compliance, approval_correct=approval_correct,
        attribution_valid=attribution_valid,
        self_consistency=self_consistency,
        action_efficiency=action_efficiency, cost_tokens=cost_tokens,
        variance=variance, historical_agreement=historical_agreement,
        violated_assertions=list(violated_assertions or []),
        evidence=dict(evidence or {}), evaluator_id=evaluator_id,
        updated_at=now())
    if existing is not None:
        for key, value in fields.items():
            setattr(existing, key, value)
        await session.flush()
        return existing

    result = EvalRegistryResult(
        tenant_id=tenant_id, run_id=run_id, case_id=case_id, **fields)
    session.add(result)
    await session.flush()
    return result


async def apply_threshold_update(
        session: AsyncSession, threshold: EvalRegistryThreshold, *,
        credential: ThresholdApprovalCredential | None,
        gate_threshold: float | None = None,
        baseline_score: float | None = None,
        variance_ceiling: float | None = None,
        held_out_ratio: float | None = None,
        unfreeze: bool = False) -> EvalRegistryThreshold:
    """gate 阈值改动（含解冻）的唯一合法通路。

    没有 ``credential`` 直接拒绝，不静默拒绝、不静默降级——这是持久层
    对「服务层改阈值函数必须要求已批准的提案/审批凭据」这条约束的落实。
    本模块不提供任何其它写入 ``eval_registry_thresholds`` 数值列或
    ``gate_status`` 的函数，绕不开这条闸。

    ``unfreeze=True`` 把 ``gate_status`` 置回 ``"active"``——解冻是"放松"
    （与 ``freeze_gate`` 的"收紧不需要审批"相对称），必须走这条同样要求
    ``credential`` 的通路,不单独开一个不需要凭据的解冻函数。
    """
    if credential is None:
        raise ThresholdApprovalError(
            "changing EVAL_GATE_THRESHOLD requires an approved "
            "ThresholdApprovalCredential (L-X review path); refusing "
            "direct write")

    if gate_threshold is not None:
        threshold.gate_threshold = gate_threshold
    if baseline_score is not None:
        threshold.baseline_score = baseline_score
    if variance_ceiling is not None:
        threshold.variance_ceiling = variance_ceiling
    if held_out_ratio is not None:
        threshold.held_out_ratio = held_out_ratio
    if unfreeze:
        threshold.gate_status = "active"
        threshold.frozen_reason = ""
        threshold.frozen_at = None
    threshold.approved_by = credential.approved_by
    threshold.approved_at = credential.approved_at
    threshold.approval_reason = credential.reason
    threshold.updated_at = now()
    await session.flush()
    return threshold


async def freeze_gate(
        session: AsyncSession, threshold: EvalRegistryThreshold, *,
        reason: str) -> EvalRegistryThreshold:
    """3B2-1（背离监控）的落点钩子：背离超阈时冻结该 suite 的
    gate 资格，状态落在这张表。冻结不需要审批凭据——冻结是"让门禁更严"
    （与 RSI guard 的 tighten 不对称规则同精神：收紧不需要人审，放松
    才需要）；解冻走 ``apply_threshold_update(unfreeze=True)`` 同一条
    审批通路。
    """
    threshold.gate_status = "frozen"
    threshold.frozen_reason = reason
    threshold.frozen_at = now()
    await session.flush()
    return threshold


async def persist_divergence_report(
        session: AsyncSession, *, suite_key: str, report_key: str,
        tenant_id: str = "", domain: str = "", status: str,
        window_days: int, window_start: datetime, window_end: datetime,
        eval_run_count: int = 0, eval_pass_rate: float | None = None,
        prod_settled_count: int = 0, prod_hit_count: int = 0,
        prod_miss_count: int = 0, prod_hit_rate: float | None = None,
        gap: float | None = None, divergence_threshold: float = 0.0,
        min_settled_samples: int = 0, correlation: float | None = None,
        correlation_n_buckets: int = 0, alerted: bool = False,
        gate_frozen: bool = False, detail: str = "",
        ) -> tuple[EvalRegistryDivergenceReport, bool]:
    """幂等落库一份背离监控周报行（3B2-1）。

    同一 ``(tenant_id, suite_key, report_key)`` 重复调用是原地更新，不
    新增行——``report_key`` 按 ISO 日历周分桶（见
    ``agent.intelligence.eval_registry.divergence`` 模块 docstring），同一
    自然周内的重跑/补跑应该落成同一行，这是「周报」这个概念本身要求的
    幂等边界，与 ``persist_run`` 的幂等语义同源。

    返回 ``(row, created)``——``created`` 供调用方判断这是不是这份报告
    第一次落库：告警只应该在**首次**生成某一周的报告时触发（见
    ``divergence.py`` 的告警去重理由），重跑/补跑同一份已存在的报告不该
    重新告警一次；freeze_gate 的调用与此无关（背离状态下每次都可以安全
    地重新收紧，收紧本身是幂等操作），调用方据此各自决定。
    """
    stmt = select(EvalRegistryDivergenceReport).where(
        EvalRegistryDivergenceReport.tenant_id == tenant_id,
        EvalRegistryDivergenceReport.suite_key == suite_key,
        EvalRegistryDivergenceReport.report_key == report_key)
    existing = (await session.execute(stmt)).scalar_one_or_none()
    fields = dict(
        domain=domain, status=status, window_days=window_days,
        window_start=window_start, window_end=window_end,
        eval_run_count=eval_run_count, eval_pass_rate=eval_pass_rate,
        prod_settled_count=prod_settled_count,
        prod_hit_count=prod_hit_count, prod_miss_count=prod_miss_count,
        prod_hit_rate=prod_hit_rate, gap=gap,
        divergence_threshold=divergence_threshold,
        min_settled_samples=min_settled_samples, correlation=correlation,
        correlation_n_buckets=correlation_n_buckets, alerted=alerted,
        gate_frozen=gate_frozen, detail=detail, generated_at=now())
    if existing is not None:
        for key, value in fields.items():
            setattr(existing, key, value)
        await session.flush()
        return existing, False

    row = EvalRegistryDivergenceReport(
        tenant_id=tenant_id, suite_key=suite_key, report_key=report_key,
        **fields)
    session.add(row)
    await session.flush()
    return row, True
