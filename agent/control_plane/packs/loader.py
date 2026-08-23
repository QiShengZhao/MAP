"""Explicit, contract-only connector pack loader (3J7).

The registry owns the persisted application records; this module supplies
small, deterministic integration samples for onboarding and contract tests.
Every dimension is explicit so a ``sim`` pack can never silently become a
``prod`` pack, and unknown application/version/environment values fail closed.
"""
from __future__ import annotations

from dataclasses import dataclass
import re
from typing import Callable

from agent.control_plane.contracts import (
    ApplicationManifest,
    CapabilityContract,
    ConnectorContract,
    DataSourceContract,
)


class PackLoadError(ValueError):
    """The requested application pack identity is not allowlisted."""


@dataclass(frozen=True)
class CapabilityRoute:
    """The only allowed capability -> source -> connector routing decision."""

    capability_name: str
    source_id: str
    connector_id: str
    access: str


@dataclass(frozen=True)
class ConnectorPack:
    """A secret-free manifest plus its explicitly scoped data sources."""

    manifest: ApplicationManifest
    data_sources: tuple[DataSourceContract, ...]
    routes: tuple[CapabilityRoute, ...]

    @property
    def application_id(self) -> str:
        return self.manifest.application_id

    @property
    def version(self) -> str:
        return self.manifest.version

    @property
    def tenant_id(self) -> str:
        return self.manifest.tenant_id

    @property
    def env(self) -> str:
        return self.manifest.env

    def __post_init__(self) -> None:
        source_ids = {source.source_id for source in self.data_sources}
        connector_ids = {connector.connector_id for connector in self.manifest.connector_packs}
        capability_by_name = {capability.name: capability for capability in self.manifest.capabilities}
        if len(source_ids) != len(self.data_sources):
            raise PackLoadError("pack data source ids must be unique")
        if len(connector_ids) != len(self.manifest.connector_packs):
            raise PackLoadError("pack connector ids must be unique")
        if len(self.routes) != len(capability_by_name):
            raise PackLoadError("every capability must have exactly one route")
        if {route.capability_name for route in self.routes} != set(capability_by_name):
            raise PackLoadError("pack routes must cover every capability exactly once")
        if len({route.capability_name for route in self.routes}) != len(self.routes):
            raise PackLoadError("capability routes must be unique")
        sources = {source.source_id: source for source in self.data_sources}
        connectors = {
            connector.connector_id: connector
            for connector in self.manifest.connector_packs
        }
        for route in self.routes:
            capability = capability_by_name.get(route.capability_name)
            source = sources.get(route.source_id)
            connector = connectors.get(route.connector_id)
            if capability is None or source is None or connector is None:
                raise PackLoadError("capability route references an unknown object")
            if route.access not in {"read", "write"}:
                raise PackLoadError("capability route access is invalid")
            if route.access != capability.access:
                raise PackLoadError("capability route access does not match capability")
            if source.tenant_id != self.tenant_id or source.env != self.env:
                raise PackLoadError("capability route source scope mismatch")
            if connector.tenant_id != self.tenant_id or connector.env != self.env:
                raise PackLoadError("capability route connector scope mismatch")
            expected = ("data_api", "read_only") if route.access == "read" else ("http_api", "read_write")
            if (source.protocol, source.access_mode) != expected:
                raise PackLoadError("capability route source mode/protocol is unsafe")
            if connector.protocol != expected[0]:
                raise PackLoadError("capability route connector protocol is unsafe")
        for source in self.data_sources:
            if source.tenant_id != self.tenant_id or source.env != self.env:
                raise PackLoadError("pack data source tenant/env mismatch")
        for connector in self.manifest.connector_packs:
            if connector.tenant_id != self.tenant_id or connector.env != self.env:
                raise PackLoadError("pack connector tenant/env mismatch")
        for capability in self.manifest.capabilities:
            if capability.tenant_id != self.tenant_id or capability.env != self.env:
                raise PackLoadError("pack capability tenant/env mismatch")


_VERSION = "1.0.0"
_SUPPORTED_ENVS = frozenset({"sim", "prod"})
_TENANT_SLUG = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,127}$")


def _write_capability(
    *, application_id: str, name: str, scope: str, version: str,
    tenant_id: str, env: str,
) -> CapabilityContract:
    return CapabilityContract(
        application_id=application_id, name=name, version=version,
        tenant_id=tenant_id, env=env, access="write",
        operation_scope=(scope,), risk_level="high", approval_required=True,
        approval_role="tenant_admin", idempotency_key="{tenant_id}:{request_id}",
    )


def _read_capability(
    *, application_id: str, name: str, scope: str, version: str,
    tenant_id: str, env: str,
) -> CapabilityContract:
    return CapabilityContract(
        application_id=application_id, name=name, version=version,
        tenant_id=tenant_id, env=env, access="read",
        operation_scope=(scope,), risk_level="low", approval_required=False,
    )


def _connector(
    *, application_id: str, domain: str, version: str,
    tenant_id: str, env: str, access: str,
) -> ConnectorContract:
    protocol = "data_api" if access == "read" else "http_api"
    suffix = "read" if access == "read" else "write"
    return ConnectorContract(
        connector_id=f"{application_id}-{domain}-{suffix}-api", version=version,
        tenant_id=tenant_id, env=env, protocol=protocol,
        endpoint=f"https://api.example.com/{env}/{application_id}/{domain}/{suffix}",
        secret_ref=f"vault://{tenant_id}/{env}/{application_id}/{domain}/{suffix}",
    )


def _source(
    *, application_id: str, domain: str, scope: str, version: str,
    tenant_id: str, env: str, access: str,
) -> DataSourceContract:
    protocol = "data_api" if access == "read" else "http_api"
    suffix = "read" if access == "read" else "write"
    return DataSourceContract(
        source_id=f"{application_id}-{domain}-{suffix}", version=version,
        tenant_id=tenant_id, env=env, protocol=protocol,
        endpoint=f"https://api.example.com/{env}/{application_id}/{domain}/{suffix}",
        table_allowlist=(domain,), field_allowlist=(f"{domain}.id",),
        data_classification="confidential", freshness_sla_seconds=300,
        secret_ref=f"vault://{tenant_id}/{env}/{application_id}/{domain}/{suffix}",
        access_mode="read_only" if access == "read" else "read_write",
    )


def _manifest(
    *, application_id: str, name: str, domains: tuple[str, ...],
    version: str, tenant_id: str, env: str,
) -> ConnectorPack:
    capabilities: list[CapabilityContract] = []
    connectors: list[ConnectorContract] = []
    sources: list[DataSourceContract] = []
    routes: list[CapabilityRoute] = []
    for domain in domains:
        scope = f"{domain}:read"
        capabilities.append(_read_capability(
            application_id=application_id, name=f"{domain}.read", scope=scope,
            version=version, tenant_id=tenant_id, env=env))
        read_connector = _connector(
            application_id=application_id, domain=domain, version=version,
            tenant_id=tenant_id, env=env, access="read")
        read_source = _source(
            application_id=application_id, domain=domain, scope=scope,
            version=version, tenant_id=tenant_id, env=env, access="read")
        connectors.append(read_connector)
        sources.append(read_source)
        routes.append(CapabilityRoute(
            capability_name=f"{domain}.read", source_id=read_source.source_id,
            connector_id=read_connector.connector_id, access="read"))
        capabilities.append(_write_capability(
            application_id=application_id, name=f"{domain}.write",
            scope=f"{domain}:write", version=version,
            tenant_id=tenant_id, env=env))
        write_connector = _connector(
            application_id=application_id, domain=domain, version=version,
            tenant_id=tenant_id, env=env, access="write")
        write_source = _source(
            application_id=application_id, domain=domain, scope=scope,
            version=version, tenant_id=tenant_id, env=env, access="write")
        connectors.append(write_connector)
        sources.append(write_source)
        routes.append(CapabilityRoute(
            capability_name=f"{domain}.write", source_id=write_source.source_id,
            connector_id=write_connector.connector_id, access="write"))
    manifest = ApplicationManifest(
        application_id=application_id, name=name, version=version,
        contract_version="1.0.0", tenant_id=tenant_id, env=env,
        capabilities=tuple(capabilities), connector_packs=tuple(connectors),
        compatible_agent_versions=("agent-1",),
    )
    return ConnectorPack(manifest=manifest, data_sources=tuple(sources), routes=tuple(routes))


def _mapstore(version: str, tenant_id: str, env: str) -> ConnectorPack:
    return _manifest(
        application_id="mapstore", name="MAPstore commerce",
        domains=("products", "orders", "inventory"), version=version,
        tenant_id=tenant_id, env=env)


def _mapquant(version: str, tenant_id: str, env: str) -> ConnectorPack:
    return _manifest(
        application_id="mapquant", name="MAPquant analytics",
        domains=("analytics",), version=version,
        tenant_id=tenant_id, env=env)


def _mapindustrial(version: str, tenant_id: str, env: str) -> ConnectorPack:
    return _manifest(
        application_id="mapindustrial", name="MAPindustrial operations",
        domains=("operations",), version=version,
        tenant_id=tenant_id, env=env)


_BUILDERS: dict[str, Callable[[str, str, str], ConnectorPack]] = {
    "mapstore": _mapstore,
    "mapquant": _mapquant,
    "mapindustrial": _mapindustrial,
}


def available_pack_ids() -> tuple[str, ...]:
    """Return the explicit application allowlist in stable order."""
    return tuple(sorted(_BUILDERS))


def load_pack(
    application_id: str, *, version: str, tenant_id: str, env: str,
) -> ConnectorPack:
    """Build one pack only when all identity dimensions are allowlisted."""
    if application_id not in _BUILDERS:
        raise PackLoadError(f"unknown application pack: {application_id!r}")
    if version != _VERSION:
        raise PackLoadError(f"unsupported pack version: {version!r}")
    if env not in _SUPPORTED_ENVS:
        raise PackLoadError(f"unsupported environment: {env!r}")
    if not isinstance(tenant_id, str) or not tenant_id.strip():
        raise PackLoadError("tenant_id is required")
    if not _TENANT_SLUG.fullmatch(tenant_id.strip()):
        raise PackLoadError("tenant_id must be a safe slug")
    return _BUILDERS[application_id](version, tenant_id.strip(), env)


__all__ = [
    "CapabilityRoute", "ConnectorPack", "PackLoadError",
    "available_pack_ids", "load_pack",
]
