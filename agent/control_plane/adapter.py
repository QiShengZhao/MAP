"""ORM → contract → ToolSpec adapters + connector handler factory.

The control-plane registry returns *views* (secret-free, API-shaped DTOs) that
deliberately omit fields the runtime needs: ``input_schema``, ``output_schema``,
``approval_role``, ``idempotency_key``, ``timeout_ms``, ``secret_ref``.  This
module queries ORM rows directly and constructs the full Pydantic contracts
that ``ConnectorRuntime`` and ``ToolSpec`` require.

Mapping summary:

* ``Capability`` ORM → ``CapabilityContract`` (empty strings become ``None``
  for optional fields, because the contract's ``extra='forbid'`` model
  validator rejects ``approval_role`` when ``approval_required`` is False).
* ``Connector`` ORM → ``ConnectorContract`` (``retry_policy`` JSON →
  ``RetryPolicy``, empty ``secret_ref`` → ``None``).
* ``AgentBinding`` ORM → ``AgentBindingContract`` (empty ``approval_ref`` →
  ``None``, ``operation_scope`` list → tuple).
* ``CapabilityContract`` → ``ToolSpec`` (domain = ``application_id``, version
  coerced to int, safe defaults for reversibility/compensation).
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Callable, Awaitable

from agent.domain.agent_control_models import (
    AgentBinding, Capability, Connector,
)
from .contracts import (
    AgentBindingContract, CapabilityContract, ConnectorContract, RetryPolicy,
)
from .runtime import ConnectorRuntime, TransportResult
from agent.engine.contracts import ApprovalRule, ToolSpec


# ---------------------------------------------------------------- ORM → contract

def capability_row_to_contract(row: Capability) -> CapabilityContract:
    return CapabilityContract(
        application_id=row.application_id,
        name=row.name,
        version=row.version,
        tenant_id=row.tenant_id,
        env=row.env,
        input_schema=row.input_schema or {},
        output_schema=row.output_schema or {},
        access=row.access,
        operation_scope=tuple(row.operation_scope or []),
        risk_level=row.risk_level,
        approval_required=row.approval_required,
        approval_role=(row.approval_role or None) or None,
        idempotency_key=(row.idempotency_key or None) or None,
        timeout_ms=row.timeout_ms,
    )


def connector_row_to_contract(row: Connector) -> ConnectorContract:
    retry_data = row.retry_policy or {}
    return ConnectorContract(
        connector_id=row.connector_id,
        version=row.version,
        tenant_id=row.tenant_id,
        env=row.env,
        protocol=row.protocol,
        endpoint=row.endpoint,
        secret_ref=(row.secret_ref or None) or None,
        timeout_ms=30_000,
        retry=RetryPolicy.model_validate(retry_data),
        idempotency_supported=True,
    )


def binding_row_to_contract(row: AgentBinding) -> AgentBindingContract:
    # ``expires_at`` is stored as ``DateTime`` (without timezone) in both
    # SQLite and PostgreSQL migrations.  SQLAlchemy returns a naive datetime
    # on read-back, but ``AgentBindingContract`` requires an explicit
    # timezone.  Re-attach UTC — the value was written as UTC.
    expiry = row.expires_at
    if expiry is not None and expiry.tzinfo is None:
        expiry = expiry.replace(tzinfo=timezone.utc)
    return AgentBindingContract(
        binding_id=row.binding_id,
        version=row.version,
        tenant_id=row.tenant_id,
        env=row.env,
        application_id=row.application_id,
        capability_name=row.capability_name,
        capability_version=row.capability_version,
        data_source_id=row.data_source_id,
        operation_scope=tuple(row.operation_scope or []),
        expires_at=expiry,
        approval_ref=(row.approval_ref or None) or None,
        revoked=row.revoked,
    )


# ---------------------------------------------------------------- contract → ToolSpec

def capability_to_toolspec(
    cap: CapabilityContract, application_id: str,
) -> ToolSpec:
    """Adapt a CapabilityContract into a ToolSpec the Runner can register.

    The capability ``name`` (e.g. ``"inventory.read"``) is namespaced under
    the application_id domain to satisfy ToolSpec's ``<domain>.<entity>.<action>``
    invariant.  If the capability name lacks a dot, a ``default`` segment is
    inserted so the full name always has ≥2 dots.
    """
    cap_name = cap.name
    if "." not in cap_name:
        cap_name = f"default.{cap_name}"
    full_name = f"{application_id}.{cap_name}"

    approval = (
        ApprovalRule.mandatory(cap.approval_role or "tenant_admin")
        if cap.approval_required
        else ApprovalRule.never()
    )

    return ToolSpec(
        name=full_name,
        version=1,
        domain=application_id,
        description=cap.name,
        input_schema=cap.input_schema or {"type": "object", "properties": {}},
        output_schema=cap.output_schema or {"type": "object", "properties": {}},
        risk=cap.risk_level,
        approval=approval,
        reversibility="reversible",
        idempotency_key="{run_id}:" + full_name,
    )


# ---------------------------------------------------------------- handler factory

def make_connector_handler(
    runtime: ConnectorRuntime,
    binding_contract: AgentBindingContract,
    capability_contract: CapabilityContract,
    connector_contract: ConnectorContract,
    app_version: str,
    env: str,
) -> Callable[..., Awaitable[str]]:
    """Create an async handler ``(ctx, **kwargs) -> str`` for one capability.

    The handler closure pre-captures the binding/capability/connector contracts
    so ConnectorRuntime.invoke() can skip binding_resolver entirely (passing
    contracts directly).  The ``operation`` is the capability name, and the
    ``operation_scope`` comes from the capability contract.  For write
    capabilities an idempotency key is derived from ``ctx.run_id``.
    """

    async def handler(ctx, **kwargs):
        is_write = capability_contract.access == "write"
        idem_key = (
            f"{ctx.run_id}:{capability_contract.name}" if is_write else None
        )
        result: TransportResult = await runtime.invoke(
            binding=binding_contract,
            tenant_id=ctx.tenant_id,
            env=env,
            operation=capability_contract.name,
            operation_scope=capability_contract.operation_scope,
            payload=kwargs,
            capability=capability_contract,
            connector=connector_contract,
            application_version=app_version,
            idempotency_key=idem_key,
        )
        payload = result.payload
        if isinstance(payload, str):
            return payload
        return json.dumps(payload, ensure_ascii=False)

    return handler
