"""Persistence boundary for the 3I Metric Registry.

``MetricSpec`` is deliberately only an ORM model.  All writes go through this
module so a calculation change cannot silently mutate the active definition
without a new immutable ``MetricVersion`` and a human approval record.
"""
from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from thor.domain.metric_models import MetricSpec, MetricVersion


class MetricRegistryError(ValueError):
    """Base error for invalid registry operations."""


class MetricNotFoundError(MetricRegistryError):
    pass


class MetricAlreadyExistsError(MetricRegistryError):
    pass


class MetricApprovalRequired(MetricRegistryError):
    pass


class MetricDefinitionError(MetricRegistryError):
    pass


class MetricDependencyCycle(MetricDefinitionError):
    pass


@dataclass(frozen=True)
class MetricApproval:
    """Human review credential required for semantic metric changes."""

    approved_by: str
    reason: str
    proposal_ref: str = ""

    def __post_init__(self) -> None:
        if not self.approved_by.strip() or not self.reason.strip():
            raise MetricApprovalRequired(
                "metric changes require approved_by and a non-empty reason")


# This is a registry-time allowlist, not a query-time authorization list.  It
# mirrors the versioned DDL names and prevents a typo such as ``dws_sku_daly``
# from being accepted into the Authority.  Callers may pass a larger catalog
# to ``validate_calc_sql`` for deployments with additional registered tables.
KNOWN_ANALYTICS_TABLES = frozenset({
    "dwd_order_item_detail", "dwd_funnel_event_detail", "dwd_inventory_movement",
    "dws_sku_daily", "dws_tenant_daily", "dws_channel_daily",
    "ads_daily_operations", "ads_conversion_funnel", "ads_inventory_turnover",
    "ads_commerce_overview", "ads_crm_overview", "ads_settlement_report",
    "ads_agent_metrics", "ads_platform_overview", "ads_usage_summary",
    "dwd_crm_overview_daily", "dwd_settlement_report_daily",
    "dwd_agent_metrics_daily", "dwd_platform_overview_daily",
    "dwd_usage_summary_daily",
    "ods_orders", "ods_order_items", "ods_products", "ods_inventory",
    "ods_customers", "ods_shop_funnel_events", "ods_analytics_events",
    "fact_agent_runs", "fact_trajectory_steps", "fact_model_calls",
    "fact_tool_calls", "fact_retrievals", "fact_handoffs", "fact_outcomes",
    "fact_cost", "fact_domain_events", "fact_risk_metrics",
})
_TABLE_REF = re.compile(r"\b(?:from|join)\s+([\w`.\"-]+)", re.I)


def _table_name(raw: str) -> str:
    return raw.replace("`", "").replace('"', "").split(".")[-1].lower()


def validate_calc_sql(calc_sql: str, depends_on_tables: Iterable[str],
                      *, available_tables: Iterable[str] = ()) -> tuple[str, ...]:
    """Validate table references and return normalized dependency names.

    SQL is metadata, never executed by this function.  We only permit table
    references that are declared by the metric and known to the analytics DDL;
    this catches missing-table definitions during registration rather than at
    the first dashboard request.
    """
    if not isinstance(calc_sql, str) or not calc_sql.strip():
        raise MetricDefinitionError("calc_sql must be a non-empty SQL expression")
    deps = tuple(dict.fromkeys(_table_name(str(t)) for t in depends_on_tables if str(t).strip()))
    catalog = set(KNOWN_ANALYTICS_TABLES) | {
        _table_name(str(t)) for t in available_tables
    }
    refs = tuple(_table_name(m.group(1)) for m in _TABLE_REF.finditer(calc_sql))
    unknown = sorted(set(refs) - catalog)
    if unknown:
        raise MetricDefinitionError(
            f"calc_sql references unknown analytics table(s): {', '.join(unknown)}")
    undeclared = sorted(set(refs) - set(deps))
    if undeclared:
        raise MetricDefinitionError(
            "calc_sql references tables not declared in depends_on_tables: "
            + ", ".join(undeclared))
    missing = sorted(set(deps) - catalog)
    if missing:
        raise MetricDefinitionError(
            f"depends_on_tables contains unknown table(s): {', '.join(missing)}")
    return deps


def _version_snapshot(spec: MetricSpec, *, version: int, change_reason: str,
                      created_by: str) -> MetricVersion:
    return MetricVersion(
        spec_id=spec.id, version=version, calc_sql=spec.calc_sql,
        business_definition=spec.business_definition,
        dimensions=list(spec.dimensions or []),
        depends_on_tables=list(spec.depends_on_tables or []),
        change_reason=change_reason, created_by=created_by)


async def get_metric(session: AsyncSession, name: str, *, active_only: bool = False) -> MetricSpec | None:
    stmt = select(MetricSpec).where(MetricSpec.name == name)
    if active_only:
        stmt = stmt.where(MetricSpec.status == "active")
    return await session.scalar(stmt)


async def list_metrics(session: AsyncSession, *, active_only: bool = False) -> list[MetricSpec]:
    stmt = select(MetricSpec).order_by(MetricSpec.name)
    if active_only:
        stmt = stmt.where(MetricSpec.status == "active")
    return list((await session.scalars(stmt)).all())


async def register_metric(
        session: AsyncSession, *, name: str, display_name: str,
        business_definition: str, calc_sql: str,
        dimensions: Iterable[str], depends_on_tables: Iterable[str],
        owner: str, status: str = "active", created_by: str = "",
        available_tables: Iterable[str] = ()) -> MetricSpec:
    """Register version 1 and its immutable snapshot atomically."""
    if await get_metric(session, name):
        raise MetricAlreadyExistsError(f"metric already registered: {name!r}")
    if not name.strip() or not display_name.strip() or not business_definition.strip():
        raise MetricDefinitionError("name, display_name and business_definition are required")
    if status not in {"draft", "active", "deprecated"}:
        raise MetricDefinitionError(f"unknown metric status: {status!r}")
    dims = tuple(dict.fromkeys(str(d).strip() for d in dimensions if str(d).strip()))
    if not dims:
        raise MetricDefinitionError("every metric must declare at least one dimension")
    tables = validate_calc_sql(calc_sql, depends_on_tables,
                               available_tables=available_tables)
    spec = MetricSpec(name=name.strip(), display_name=display_name.strip(),
                      business_definition=business_definition.strip(), calc_sql=calc_sql.strip(),
                      dimensions=list(dims), depends_on_tables=list(tables),
                      owner=owner.strip(),
                      current_version=1, status=status)
    session.add(spec)
    await session.flush()
    session.add(_version_snapshot(spec, version=1, change_reason="initial registration",
                                  created_by=created_by or owner))
    await session.flush()
    return spec


async def update_metric(
        session: AsyncSession, *, name: str, approval: MetricApproval | None = None,
        display_name: str | None = None, business_definition: str | None = None,
        calc_sql: str | None = None, dimensions: Iterable[str] | None = None,
        depends_on_tables: Iterable[str] | None = None,
                      owner: str | None = None,
        status: str | None = None, created_by: str = "") -> MetricSpec:
    """Update metadata; semantic changes append a new version and require approval."""
    spec = await get_metric(session, name)
    if spec is None:
        raise MetricNotFoundError(f"metric not registered: {name!r}")
    new_calc = spec.calc_sql if calc_sql is None else calc_sql.strip()
    new_definition = spec.business_definition if business_definition is None else business_definition.strip()
    new_dims = list(spec.dimensions or []) if dimensions is None else list(dict.fromkeys(str(d).strip() for d in dimensions if str(d).strip()))
    new_tables = list(spec.depends_on_tables or []) if depends_on_tables is None else list(depends_on_tables)
    semantic_changed = (new_calc != spec.calc_sql or new_definition != spec.business_definition
                        or new_dims != list(spec.dimensions or [])
                        or new_tables != list(spec.depends_on_tables or [])
                        )
    if semantic_changed:
        if approval is None:
            raise MetricApprovalRequired(
                "changing metric calculation requires a human approval credential")
        if not new_dims:
            raise MetricDefinitionError("every metric must declare at least one dimension")
        tables = validate_calc_sql(new_calc, new_tables)
        spec.calc_sql, spec.business_definition = new_calc, new_definition
        spec.dimensions, spec.depends_on_tables = new_dims, tables
        spec.current_version += 1
        session.add(_version_snapshot(spec, version=spec.current_version,
                                      change_reason=approval.reason,
                                      created_by=approval.approved_by or created_by))
    if display_name is not None:
        spec.display_name = display_name.strip()
    if owner is not None:
        spec.owner = owner.strip()
    if status is not None:
        if status not in {"draft", "active", "deprecated"}:
            raise MetricDefinitionError(f"unknown metric status: {status!r}")
        spec.status = status
    await session.flush()
    return spec


async def get_metric_version(session: AsyncSession, *, name: str, version: int) -> MetricVersion | None:
    spec = await get_metric(session, name)
    if spec is None:
        return None
    return await session.scalar(select(MetricVersion).where(
        MetricVersion.spec_id == spec.id, MetricVersion.version == version))
