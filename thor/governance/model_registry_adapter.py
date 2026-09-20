"""3E3-2 bridge between legacy model JSON and the Model Registry.

The JSON settings remain a read-only import source during the migration.  The
adapter never persists credentials: provider rows contain a stable
``secret_ref`` plus routing metadata only.  This module deliberately does not
make model versions routable; that gate belongs to 3E3-3.
"""
from __future__ import annotations

import hashlib
import json
import random
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from thor_platform.config import settings
from thor.domain.model_registry_models import (
    Model,
    ModelDeployment,
    ModelProvider,
    ModelRoutePolicy,
    ModelVersion,
)


class ModelRegistryImportError(ValueError):
    """Legacy JSON is malformed or cannot be represented in the registry."""


class ModelNotAdmittedError(RuntimeError):
    """A migrated Registry model exists but has no qualified version."""


class ModelRoutePolicyUnavailable(RuntimeError):
    """The enabled route-policy authority could not provide a safe answer."""


def _json_object(raw: str, label: str, default: Any) -> Any:
    try:
        value = json.loads(raw or json.dumps(default))
    except (TypeError, json.JSONDecodeError) as exc:
        raise ModelRegistryImportError(f"invalid {label} JSON") from exc
    return value


def _source_payload(
    providers_json: str | None = None,
    aliases_json: str | None = None,
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    providers = _json_object(
        settings.MODEL_PROVIDERS_JSON if providers_json is None else providers_json,
        "MODEL_PROVIDERS_JSON", [])
    aliases = _json_object(
        settings.MODEL_ALIASES_JSON if aliases_json is None else aliases_json,
        "MODEL_ALIASES_JSON", {})
    if not isinstance(providers, list) or any(not isinstance(item, dict) for item in providers):
        raise ModelRegistryImportError("MODEL_PROVIDERS_JSON must be a JSON array of objects")
    if not isinstance(aliases, dict) or any(
            not isinstance(key, str) or not isinstance(value, str)
            for key, value in aliases.items()):
        raise ModelRegistryImportError("MODEL_ALIASES_JSON must be a string mapping")
    normalized: list[dict[str, Any]] = []
    for raw in providers:
        name = raw.get("name")
        provider_type = raw.get("type")
        if not isinstance(name, str) or not name.strip():
            raise ModelRegistryImportError("provider name is required")
        if not isinstance(provider_type, str) or not provider_type.strip():
            raise ModelRegistryImportError(f"provider {name!r} type is required")
        models = raw.get("models", [])
        model_map = raw.get("model_map", {})
        if not isinstance(models, list) or any(not isinstance(item, str) for item in models):
            raise ModelRegistryImportError(f"provider {name!r} models must be a string list")
        if not isinstance(model_map, dict) or any(
                not isinstance(key, str) or not isinstance(value, str)
                for key, value in model_map.items()):
            raise ModelRegistryImportError(f"provider {name!r} model_map must be a string mapping")
        normalized.append({
            "name": name.strip(), "type": provider_type.strip(),
            "base_url": str(raw.get("base_url", "")),
            "models": sorted(set(models)),
            "model_map": dict(sorted(model_map.items())),
            "priority": int(raw.get("priority", 1)),
            "weight": int(raw.get("weight", 10)),
            "timeout": float(raw.get("timeout", 120.0)),
        })
    normalized.sort(key=lambda item: item["name"])
    return normalized, dict(sorted(aliases.items()))


def _digest(value: Any) -> str:
    body = json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(body).hexdigest()


@dataclass(frozen=True)
class ImportReport:
    tenant_id: str
    env: str
    provider_names: tuple[str, ...]
    model_names: tuple[str, ...]
    created_providers: int
    updated_providers: int
    created_models: int
    updated_models: int
    created_versions: int = 0
    updated_versions: int = 0


@dataclass(frozen=True)
class DriftReport:
    in_sync: bool
    missing_providers: tuple[str, ...] = ()
    changed_providers: tuple[str, ...] = ()
    unexpected_providers: tuple[str, ...] = ()
    missing_models: tuple[str, ...] = ()
    changed_models: tuple[str, ...] = ()
    unexpected_models: tuple[str, ...] = ()
    missing_versions: tuple[str, ...] = ()
    changed_versions: tuple[str, ...] = ()
    unexpected_versions: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        return {
            "in_sync": self.in_sync,
            "missing_providers": list(self.missing_providers),
            "changed_providers": list(self.changed_providers),
            "unexpected_providers": list(self.unexpected_providers),
            "missing_models": list(self.missing_models),
            "changed_models": list(self.changed_models),
            "unexpected_models": list(self.unexpected_models),
            "missing_versions": list(self.missing_versions),
            "changed_versions": list(self.changed_versions),
            "unexpected_versions": list(self.unexpected_versions),
        }


async def import_json_registry(
    session: Any,
    *,
    tenant_id: str,
    env: str,
    providers_json: str | None = None,
    aliases_json: str | None = None,
) -> ImportReport:
    """Idempotently import legacy provider/model declarations.

    ``api_key`` and any credential-looking input fields are intentionally not
    persisted.  A provider's secret is represented only by a deterministic
    reference for the configured secret manager.
    """
    if not tenant_id.strip() or not env.strip():
        raise ModelRegistryImportError("tenant_id and env are required")
    providers, aliases = _source_payload(providers_json, aliases_json)
    provider_rows: dict[str, ModelProvider] = {}
    created_providers = updated_providers = 0
    for raw in providers:
        row = (await session.execute(select(ModelProvider).where(
            ModelProvider.tenant_id == tenant_id,
            ModelProvider.env == env,
            ModelProvider.name == raw["name"]))).scalar_one_or_none()
        config = {
            "secret_ref": f"config:model-provider:{tenant_id}:{env}:{raw['name']}",
            "models": raw["models"], "model_map": raw["model_map"],
            "aliases": aliases, "priority": raw["priority"],
            "weight": raw["weight"], "timeout": raw["timeout"],
            "source": "MODEL_PROVIDERS_JSON",
        }
        if row is None:
            row = ModelProvider(
                tenant_id=tenant_id, env=env, name=raw["name"],
                provider_type=raw["type"], endpoint_uri=raw["base_url"],
                config=config, status="active")
            session.add(row)
            created_providers += 1
        else:
            row.provider_type = raw["type"]
            row.endpoint_uri = raw["base_url"]
            row.config = config
            row.status = "active"
            updated_providers += 1
        provider_rows[raw["name"]] = row
    await session.flush()

    model_sources: dict[str, tuple[str, str]] = {}
    for raw in providers:
        provider_name = raw["name"]
        for model_name in raw["models"]:
            model_sources[model_name] = (provider_name, model_name)
        for alias, target in raw["model_map"].items():
            model_sources[alias] = (provider_name, target)
    # Global aliases are imported too; resolve through provider maps first.
    for alias, target in aliases.items():
        provider_name, _ = model_sources.get(target, ("", target))
        model_sources[alias] = (provider_name, target)

    created_models = updated_models = 0
    created_versions = updated_versions = 0
    for model_name, (provider_name, model_ref) in sorted(model_sources.items()):
        provider = provider_rows.get(provider_name)
        row = (await session.execute(select(Model).where(
            Model.tenant_id == tenant_id, Model.env == env,
            Model.name == model_name))).scalar_one_or_none()
        metadata = {
            "source": "MODEL_PROVIDERS_JSON",
            "model_ref": model_ref,
            "provider_name": provider_name,
            "source_digest": _digest({"model": model_name, "ref": model_ref}),
        }
        if row is None:
            row = Model(
                tenant_id=tenant_id, env=env, name=model_name,
                model_type="external", provider_id=provider.id if provider else None,
                metadata_json=metadata, status="active")
            session.add(row)
            created_models += 1
        else:
            row.model_type = "external"
            row.provider_id = provider.id if provider else None
            row.metadata_json = metadata
            row.status = "active"
            updated_models += 1
        # A JSON enrollment creates an unqualified v1 identity.  Existing
        # admitted versions remain intact on an idempotent re-import; a source
        # reference change resets only that stale v1 to the draft gate.
        await session.flush()
        version = (await session.execute(select(ModelVersion).where(
            ModelVersion.model_id == row.id,
            ModelVersion.tenant_id == tenant_id,
            ModelVersion.env == env,
            ModelVersion.version == 1))).scalar_one_or_none()
        lineage = {
            "source": "MODEL_PROVIDERS_JSON",
            "source_digest": metadata["source_digest"],
        }
        if version is None:
            session.add(ModelVersion(
                model_id=row.id, tenant_id=tenant_id, env=env, version=1,
                model_ref=model_ref, status="draft", is_routable=False,
                lineage=lineage))
            created_versions += 1
        elif version.model_ref != model_ref:
            version.model_ref = model_ref
            version.status = "draft"
            version.is_routable = False
            version.lineage = lineage
            updated_versions += 1
    await session.flush()
    return ImportReport(
        tenant_id=tenant_id, env=env,
        provider_names=tuple(sorted(provider_rows)),
        model_names=tuple(sorted(model_sources)),
        created_providers=created_providers,
        updated_providers=updated_providers,
        created_models=created_models,
        updated_models=updated_models,
        created_versions=created_versions,
        updated_versions=updated_versions)


async def detect_registry_drift(
    session: Any,
    *,
    tenant_id: str,
    env: str,
    providers_json: str | None = None,
    aliases_json: str | None = None,
) -> DriftReport:
    """Compare the read-only JSON source with the current Registry snapshot."""
    providers, aliases = _source_payload(providers_json, aliases_json)
    expected_providers = {item["name"]: item for item in providers}
    expected_models: dict[str, tuple[str, str]] = {}
    for item in providers:
        for model_name in item["models"]:
            expected_models[model_name] = (item["name"], model_name)
        for alias, target in item["model_map"].items():
            expected_models[alias] = (item["name"], target)
    for alias, target in aliases.items():
        provider_name, _ = expected_models.get(target, ("", target))
        expected_models[alias] = (provider_name, target)

    rows = (await session.execute(select(ModelProvider).where(
        ModelProvider.tenant_id == tenant_id, ModelProvider.env == env))).scalars().all()
    actual_providers = {row.name: row for row in rows}
    missing_providers = sorted(set(expected_providers) - set(actual_providers))
    unexpected_providers = sorted(set(actual_providers) - set(expected_providers))
    changed_providers: list[str] = []
    for name in sorted(set(expected_providers) & set(actual_providers)):
        expected = expected_providers[name]
        actual = actual_providers[name]
        config = actual.config or {}
        if (actual.provider_type != expected["type"] or
                actual.endpoint_uri != expected["base_url"] or
                config.get("models", []) != expected["models"] or
                config.get("model_map", {}) != expected["model_map"] or
                config.get("aliases", {}) != aliases or
                config.get("priority") != expected["priority"] or
                config.get("weight") != expected["weight"] or
                config.get("timeout") != expected["timeout"]):
            changed_providers.append(name)

    model_rows = (await session.execute(select(Model).where(
        Model.tenant_id == tenant_id, Model.env == env))).scalars().all()
    actual_models = {row.name: row for row in model_rows}
    missing_models = sorted(set(expected_models) - set(actual_models))
    unexpected_models = sorted(set(actual_models) - set(expected_models))
    changed_models: list[str] = []
    provider_map = {row.id: row.name for row in rows}
    for name in sorted(set(expected_models) & set(actual_models)):
        provider_name, model_ref = expected_models[name]
        actual = actual_models[name]
        metadata = actual.metadata_json or {}
        if (metadata.get("model_ref") != model_ref or
                metadata.get("provider_name", "") != provider_name or
                provider_map.get(actual.provider_id, "") != provider_name):
            changed_models.append(name)
    version_rows = (await session.execute(select(ModelVersion).where(
        ModelVersion.tenant_id == tenant_id, ModelVersion.env == env))).scalars().all()
    model_name_by_id = {row.id: row.name for row in model_rows}
    expected_version_keys = {
        f"{name}:v1" for name in expected_models if name in actual_models}
    actual_version_keys = {
        f"{model_name_by_id.get(row.model_id, row.model_id)}:v{row.version}"
        for row in version_rows}
    missing_versions = sorted(expected_version_keys - actual_version_keys)
    changed_versions: list[str] = []
    for version in version_rows:
        name = model_name_by_id.get(version.model_id)
        if name in expected_models and version.version == 1:
            expected_ref = expected_models[name][1]
            if version.model_ref != expected_ref:
                changed_versions.append(f"{name}:v1")
    unexpected_versions = sorted(
        key for key in actual_version_keys
        if key.split(":v", 1)[0] not in expected_models)
    return DriftReport(
        in_sync=not any((missing_providers, changed_providers,
                         unexpected_providers, missing_models, changed_models,
                         unexpected_models, missing_versions,
                         changed_versions, unexpected_versions)),
        missing_providers=tuple(missing_providers),
        changed_providers=tuple(changed_providers),
        unexpected_providers=tuple(unexpected_providers),
        missing_models=tuple(missing_models), changed_models=tuple(changed_models),
        unexpected_models=tuple(unexpected_models),
        missing_versions=tuple(missing_versions),
        changed_versions=tuple(sorted(set(changed_versions))),
        unexpected_versions=tuple(unexpected_versions))


class RegistryModelResolver:
    """Async resolver consumed by the model router's opt-in gray path."""

    def __init__(self, session_factory: Any, *, tenant_id: str, env: str) -> None:
        self.session_factory = session_factory
        self.tenant_id = tenant_id
        self.env = env

    async def resolve(self, model: str, *, tenant_id: str | None = None,
                      env: str | None = None) -> str | None:
        tid, target_env = tenant_id or self.tenant_id, env or self.env
        async with self.session_factory() as session:
            row = (await session.execute(select(Model).where(
                Model.tenant_id == tid, Model.env == target_env,
                Model.name == model, Model.status == "active"
            ))).scalar_one_or_none()
            if row is None:
                return None
            serving = (await session.execute(
                select(ModelVersion, ModelDeployment)
                .join(
                    ModelDeployment,
                    (ModelDeployment.model_version_id == ModelVersion.id)
                    & (ModelDeployment.tenant_id == ModelVersion.tenant_id)
                    & (ModelDeployment.env == ModelVersion.env),
                )
                .where(
                    ModelVersion.model_id == row.id,
                    ModelVersion.tenant_id == tid,
                    ModelVersion.env == target_env,
                    ModelVersion.is_routable.is_(True),
                    ModelVersion.status != "retired",
                    ModelDeployment.status == "serving",
                    ModelDeployment.routing_weight > 0,
                )
                .order_by(ModelDeployment.version, ModelDeployment.id)
            )).all()
            if not serving:
                raise ModelNotAdmittedError(
                    f"model {model!r} exists in Registry but has no serving deployment")
            total = sum(deployment.routing_weight
                        for _version, deployment in serving)
            point = random.random() * total
            cumulative = 0.0
            for version, deployment in serving:
                cumulative += deployment.routing_weight
                if point < cumulative:
                    return version.model_ref
            return serving[-1][0].model_ref

    async def resolve_route_policy(
        self, target: str, *, tenant_id: str | None = None,
        env: str | None = None,
    ) -> dict[str, Any] | None:
        """Return the single active provider-weight policy for a route."""
        tid, target_env = tenant_id or self.tenant_id, env or self.env
        if not tid.strip() or not target_env.strip() or not target.strip():
            raise ModelRoutePolicyUnavailable(
                "route policy resolution requires tenant_id, env and target")
        async with self.session_factory() as session:
            row = (await session.execute(select(ModelRoutePolicy).where(
                ModelRoutePolicy.tenant_id == tid,
                ModelRoutePolicy.env == target_env,
                ModelRoutePolicy.target == target,
                ModelRoutePolicy.status == "active",
            ))).scalar_one_or_none()
            if row is None:
                return None
            return {
                "policy_id": row.id,
                "version": row.version,
                "weights": dict(row.weights),
            }


# Descriptive aliases for integrations that prefer service/adapter vocabulary.
ModelRegistryAdapter = RegistryModelResolver
import_legacy_json = import_json_registry
compare_json_registry = detect_registry_drift
ModelNotAdmitted = ModelNotAdmittedError
