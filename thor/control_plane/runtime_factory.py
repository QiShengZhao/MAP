"""Build the application-aware tool registry view for the Runner.

``build_application_registry_view`` is called by ``resolve_tool_registry``
when ``application_id`` is set.  It:

1. Opens an ``AGENT_CONTROL`` session.
2. Loads the application's active capabilities, their active bindings, the
   bound data sources, and the connectors behind those data sources—querying
   ORM rows directly because the registry's *views* omit runtime fields
   (``input_schema``, ``secret_ref``, etc.).
3. Constructs a ``ConnectorRuntime`` with the HTTP transport, env-var secret
   resolver, and a policy checker.  When ``THOR_CONTROL_PLANE_POLICY_ENABLED``
   is true the real ``AccessPolicyRuntimeChecker`` is wired (per-call
   allow/deny/approval evaluation against AccessPolicy rows); otherwise the
   ``AllowAllPolicyChecker`` stub is used and only ``assert_binding_allowed``
   pure-function checks apply.
4. For each capability with a valid binding+connector chain, creates a
   ``ToolSpec`` and a handler closure that calls ``ConnectorRuntime.invoke``.
5. Returns an ``ApplicationRegistryView`` that merges platform tools (from the
   existing legacy/unified registry) with the application's tools.

If the application is not registered, has no active capabilities, or no
bindings are found, the view degrades gracefully to platform tools only—
existing agent behavior is unchanged.
"""
from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from typing import Any, Callable, Awaitable

from sqlalchemy import select

from thor.domain.agent_control_models import (
    AgentBinding, Application, Capability, Connector, DataSource,
)
from thor_platform.config import settings
from thor_platform.db import session_for
from thor_platform.db_bindings import AGENT_CONTROL

from .adapter import (
    binding_row_to_contract, capability_row_to_contract,
    capability_to_toolspec, connector_row_to_contract,
    make_connector_handler,
)
from .runtime import ConnectorRuntime
from .transport import AllowAllPolicyChecker, HttpConnectorTransport, make_secret_resolver

log = logging.getLogger("control_plane.runtime_factory")


class _SessionPerCheckPolicyLoader:
    """Open a fresh AGENT_CONTROL session for each AccessPolicy check.

    ``build_application_registry_view`` opens and closes a session to load
    capabilities/bindings/connectors, but ``ConnectorRuntime.invoke`` may be
    called long afterward when the LLM uses a tool.  This loader ensures each
    policy check has a live session without holding one open for the entire
    tool-registry lifetime.
    """

    async def __call__(self, tenant_id: str, env: str,
                       application_id: str) -> tuple:
        from .registry import ControlPlaneRegistry
        async with session_for(AGENT_CONTROL) as session:
            registry = ControlPlaneRegistry(session)
            values = await registry.list_access_policies(
                tenant_id=tenant_id, env=env)
        if type(values) is not tuple:
            return ()
        return tuple(v for v in values if v.application_id == application_id)


@dataclass
class _AppTool:
    """One application capability exposed as a Runner tool."""
    schema: dict
    handler: Callable[..., Awaitable[str]]
    approval_required: bool


class ApplicationRegistryView:
    """Combined tool view: platform tools + application tools.

    Implements the same three-method interface (``schemas`` /
    ``requires_approval`` / ``execute``) as the legacy ``ToolRegistry``
    and ``UnifiedRegistryRuntimeView`` so the Runner is agnostic to which
    view it receives.
    """

    def __init__(self, platform_view, app_tools: dict[str, _AppTool]):
        self._platform = platform_view
        self._app_tools = app_tools

    def schemas(self, only=None):
        result = self._platform.schemas(only)
        for name, tool in self._app_tools.items():
            if only is None or name in only:
                result.append({"type": "function", "function": tool.schema})
        return result

    def requires_approval(self, name, policy):
        if name in self._app_tools:
            return self._app_tools[name].approval_required
        return self._platform.requires_approval(name, policy)

    async def execute(self, ctx, call):
        tool = self._app_tools.get(call.name)
        if tool is not None:
            try:
                out = await tool.handler(ctx, **call.args)
                return out if isinstance(out, str) else json.dumps(
                    out, ensure_ascii=False)
            except TypeError as e:
                return json.dumps({"error": f"bad arguments: {e}"})
            except Exception as e:
                return json.dumps({"error": str(e)})
        return await self._platform.execute(ctx, call)


async def build_application_registry_view(
    platform_view, policy, application_id: str, env: str,
) -> ApplicationRegistryView:
    """Load application capabilities from the control plane and build a
    combined tool view.

    Degrades to platform-only if the application is unregistered, has no
    active capabilities, or no bindings are found.
    """
    tenant_id = getattr(policy, "tenant_id", "")
    if not tenant_id:
        log.warning("build_application_registry_view: policy has no tenant_id")
        return ApplicationRegistryView(platform_view, {})

    app_tools: dict[str, _AppTool] = {}

    try:
        async with session_for(AGENT_CONTROL) as session:
            # Verify the application is registered and active.
            app = await session.scalar(select(Application).where(
                Application.application_id == application_id,
                Application.tenant_id == tenant_id,
                Application.env == env,
                Application.status == "active",
            ))
            if app is None:
                log.info(
                    "application %r not found or inactive in env=%s; "
                    "degrading to platform tools", application_id, env)
                return ApplicationRegistryView(platform_view, {})

            app_version = app.version

            # Load active capabilities for this application.
            cap_rows = (await session.scalars(select(Capability).where(
                Capability.application_id == application_id,
                Capability.tenant_id == tenant_id,
                Capability.env == env,
                Capability.status == "active",
            ).order_by(Capability.name))).all()

            if not cap_rows:
                log.info("application %r has no active capabilities", application_id)
                return ApplicationRegistryView(platform_view, {})

            # Load active, non-revoked bindings for this application.
            binding_rows = (await session.scalars(select(AgentBinding).where(
                AgentBinding.application_id == application_id,
                AgentBinding.tenant_id == tenant_id,
                AgentBinding.env == env,
                AgentBinding.status == "active",
                AgentBinding.revoked.is_(False),
            ))).all()

            if not binding_rows:
                log.info("application %r has no active bindings", application_id)
                return ApplicationRegistryView(platform_view, {})

            # Index bindings by (capability_name, capability_version).
            bindings_by_cap: dict[tuple[str, str], AgentBinding] = {}
            for b in binding_rows:
                key = (b.capability_name, b.capability_version)
                if key not in bindings_by_cap:
                    bindings_by_cap[key] = b

            # Pre-load data sources and connectors for all bindings.
            source_ids = {b.data_source_id for b in binding_rows}
            ds_rows = {}
            if source_ids:
                for ds in (await session.scalars(select(DataSource).where(
                    DataSource.tenant_id == tenant_id,
                    DataSource.env == env,
                    DataSource.source_id.in_(source_ids),
                ))).all():
                    ds_rows[ds.source_id] = ds

            connector_ids = {
                ds.connector_id for ds in ds_rows.values() if ds.connector_id
            }
            conn_rows = {}
            if connector_ids:
                for conn in (await session.scalars(select(Connector).where(
                    Connector.tenant_id == tenant_id,
                    Connector.env == env,
                    Connector.connector_id.in_(connector_ids),
                    Connector.status == "active",
                ))).all():
                    conn_rows[conn.connector_id] = conn

            # Build the ConnectorRuntime (shared across all capabilities).
            transport = HttpConnectorTransport()
            secret_resolver = make_secret_resolver()
            if settings.THOR_CONTROL_PLANE_POLICY_ENABLED:
                from .access_policy_runtime import make_access_policy_checker
                policy_checker = make_access_policy_checker(
                    _SessionPerCheckPolicyLoader())
                log.info(
                    "application %s: AccessPolicyRuntimeChecker enabled "
                    "(per-call policy enforcement active)", application_id)
            else:
                policy_checker = AllowAllPolicyChecker()
            runtime = ConnectorRuntime(
                transport=transport,
                secret_resolver=secret_resolver,
                policy_checker=policy_checker,
            )

            # For each capability with a valid binding+connector chain,
            # create a ToolSpec and handler.
            for cap_row in cap_rows:
                cap_key = (cap_row.name, cap_row.version)
                binding_row = bindings_by_cap.get(cap_key)
                if binding_row is None:
                    continue

                ds = ds_rows.get(binding_row.data_source_id)
                if ds is None or not ds.connector_id:
                    continue

                conn_row = conn_rows.get(ds.connector_id)
                if conn_row is None:
                    continue

                try:
                    cap_contract = capability_row_to_contract(cap_row)
                    binding_contract = binding_row_to_contract(binding_row)
                    conn_contract = connector_row_to_contract(conn_row)
                    spec = capability_to_toolspec(cap_contract, application_id)
                    handler = make_connector_handler(
                        runtime, binding_contract, cap_contract,
                        conn_contract, app_version, env,
                    )
                except Exception as exc:
                    log.warning(
                        "skipping capability %s.%s: %s",
                        application_id, cap_row.name, exc)
                    continue

                app_tools[spec.name] = _AppTool(
                    schema={
                        "name": spec.name,
                        "description": spec.description,
                        "parameters": spec.input_schema,
                    },
                    handler=handler,
                    approval_required=cap_contract.approval_required,
                )

    except Exception as exc:
        log.exception(
            "build_application_registry_view failed for app=%s: %s; "
            "degrading to platform tools", application_id, exc)
        return ApplicationRegistryView(platform_view, {})

    log.info(
        "application %s: loaded %d capability tool(s) from control plane",
        application_id, len(app_tools))
    return ApplicationRegistryView(platform_view, app_tools)
