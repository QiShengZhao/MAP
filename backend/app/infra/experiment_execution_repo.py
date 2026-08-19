"""DB sink/query helpers for 3D2 execution facts."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domain.experiment_execution_models import ExperimentReport, ShadowDecision
from agent.intelligence.experiment.analysis import MetricRegistryReport
from agent.intelligence.experiment.shadow import ShadowRecord, ShadowStats, aggregate_shadow


def _record_to_model(record: ShadowRecord) -> ShadowDecision:
    observed = datetime.fromisoformat(record.observed_at.replace("Z", "+00:00"))
    if observed.tzinfo is not None:
        observed = observed.replace(tzinfo=None)
    return ShadowDecision(
        id=record.id, experiment_id=record.experiment_id,
        tenant_id=record.tenant_id, env=record.env, unit_id=record.unit_id,
        candidate_id=record.candidate_id,
        production_variant=record.production_variant,
        shadow_variant=record.shadow_variant,
        production_decision=record.production_decision,
        shadow_decision=record.shadow_decision,
        decision_match=record.decision_match,
        production_outcome=record.production_outcome,
        counterfactual_outcome=record.counterfactual_outcome,
        observed_at=observed)


def _model_to_record(row: ShadowDecision) -> ShadowRecord:
    observed = row.observed_at
    if observed.tzinfo is None:
        observed = observed.replace(tzinfo=timezone.utc)
    return ShadowRecord(
        id=row.id, experiment_id=row.experiment_id, tenant_id=row.tenant_id,
        env=row.env, unit_id=row.unit_id, candidate_id=row.candidate_id,
        production_variant=row.production_variant, shadow_variant=row.shadow_variant,
        production_decision=row.production_decision, shadow_decision=row.shadow_decision,
        production_outcome=row.production_outcome,
        counterfactual_outcome=row.counterfactual_outcome,
        observed_at=observed.isoformat())


async def record_shadow(session: AsyncSession, record: ShadowRecord) -> ShadowDecision:
    """Persist one shadow fact; duplicate unit/window writes are idempotent."""
    existing = await session.scalar(select(ShadowDecision).where(
        ShadowDecision.experiment_id == record.experiment_id,
        ShadowDecision.tenant_id == record.tenant_id,
        ShadowDecision.unit_id == record.unit_id,
        ShadowDecision.observed_at == _record_to_model(record).observed_at))
    if existing is not None:
        return existing
    row = _record_to_model(record)
    session.add(row)
    await session.flush()
    return row


async def list_shadow(session: AsyncSession, *, experiment_id: str,
                      tenant_id: str | None = None,
                      env: str | None = None) -> list[ShadowDecision]:
    query = select(ShadowDecision).where(ShadowDecision.experiment_id == experiment_id)
    if tenant_id is not None:
        query = query.where(ShadowDecision.tenant_id == tenant_id)
    if env is not None:
        query = query.where(ShadowDecision.env == env)
    return list((await session.scalars(query.order_by(ShadowDecision.observed_at))).all())


async def shadow_stats(session: AsyncSession, *, experiment_id: str,
                       tenant_id: str | None = None,
                       env: str | None = None) -> ShadowStats:
    rows = await list_shadow(session, experiment_id=experiment_id,
                             tenant_id=tenant_id, env=env)
    return aggregate_shadow((_model_to_record(row) for row in rows),
                            experiment_id=experiment_id,
                            tenant_id=tenant_id, env=env)


async def record_report(session: AsyncSession, *, report: MetricRegistryReport,
                        tenant_id: str) -> ExperimentReport:
    row = ExperimentReport(
        id=report.report_id, experiment_id=report.experiment_id,
        tenant_id=tenant_id, metric_name=report.metric_name,
        metric_source=report.metric_source, metric_version=report.metric_version,
        env=report.env, status=report.status, control_n=report.control_n,
        variant_n=report.variant_n, control_mean=report.control_mean,
        variant_mean=report.variant_mean, uplift=report.uplift,
        p_value=report.p_value, significant=report.significant,
        guardrails_passed=report.guardrails_passed,
        eligible_for_promotion=report.eligible_for_promotion,
        guardrails=list(report.guardrails))
    session.add(row)
    await session.flush()
    return row


async def list_reports(session: AsyncSession, *, experiment_id: str,
                       tenant_id: str | None = None) -> list[ExperimentReport]:
    query = select(ExperimentReport).where(ExperimentReport.experiment_id == experiment_id)
    if tenant_id is not None:
        query = query.where(ExperimentReport.tenant_id == tenant_id)
    return list((await session.scalars(query.order_by(ExperimentReport.created_at))).all())
