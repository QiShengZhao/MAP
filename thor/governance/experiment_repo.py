"""Persistence primitives for the Experiment Service.

This module intentionally contains no assignment policy or guardrail
judgement.  Those decisions belong to ``intelligence.experiment.service``;
the repository only provides scoped reads and idempotent writes.
"""
from __future__ import annotations

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from thor.domain.intelligence_models import (Assignment, Experiment,
                                             GuardrailMetric, HoldoutMember,
                                             StopCondition, Variant)


async def get_experiment(session: AsyncSession, experiment_id: str, *,
                         tenant_id: str | None = None) -> Experiment | None:
    query = select(Experiment).where(Experiment.id == experiment_id)
    if tenant_id is not None:
        query = query.where(Experiment.tenant_id == tenant_id)
    return await session.scalar(query)


async def get_variants(session: AsyncSession, experiment_id: str) -> list[Variant]:
    return list((await session.scalars(
        select(Variant).where(Variant.experiment_id == experiment_id)
        .order_by(Variant.key))).all())


async def get_assignment(session: AsyncSession, *, experiment_id: str,
                         tenant_id: str, unit_type: str,
                         unit_key: str) -> Assignment | None:
    return await session.scalar(select(Assignment).where(
        Assignment.experiment_id == experiment_id,
        Assignment.tenant_id == tenant_id,
        Assignment.unit_type == unit_type,
        Assignment.unit_key == unit_key))


async def get_holdout_member(session: AsyncSession, *, tenant_id: str,
                             env: str, unit_type: str,
                             unit_key: str) -> HoldoutMember | None:
    return await session.scalar(select(HoldoutMember).where(
        HoldoutMember.tenant_id == tenant_id,
        HoldoutMember.env == env,
        HoldoutMember.unit_type == unit_type,
        HoldoutMember.unit_key == unit_key))


async def list_guardrails(session: AsyncSession,
                          experiment_id: str) -> list[GuardrailMetric]:
    return list((await session.scalars(select(GuardrailMetric).where(
        GuardrailMetric.experiment_id == experiment_id,
        GuardrailMetric.enabled.is_(True)).order_by(GuardrailMetric.metric_name))).all())


async def get_stop_condition(session: AsyncSession, *, experiment_id: str,
                             condition_type: str) -> StopCondition | None:
    return await session.scalar(select(StopCondition).where(
        StopCondition.experiment_id == experiment_id,
        StopCondition.condition_type == condition_type))
