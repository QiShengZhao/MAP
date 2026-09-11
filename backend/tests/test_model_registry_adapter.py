"""3E3-2 legacy JSON enrollment, drift and router gray-path contracts."""

import json
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from thor.intelligence.model_registry.service import (
    BenchmarkEvidence,
    ModelAdmissionService,
    ModelDeploymentService,
)
from thor.domain.model_registry_models import Model, ModelDeployment, ModelProvider, ModelVersion
from thor.governance.model_registry_adapter import ModelNotAdmittedError, RegistryModelResolver, ModelRegistryImportError, detect_registry_drift, import_json_registry
from thor.llm_runtime.model_router import ModelRouter


PROVIDERS = json.dumps([{
    "name": "openai",
    "type": "openai",
    "api_key": "sk-must-never-be-stored",
    "base_url": "https://api.example.test/v1",
    "models": ["gpt-4o"],
    "model_map": {"fast": "gpt-4o"},
    "priority": 2,
    "weight": 7,
    "timeout": 40,
}])
ALIASES = json.dumps({"default": "fast"})


async def test_json_registry_import_is_idempotent_and_never_stores_credentials(
        db_session):
    first = await import_json_registry(
        db_session, tenant_id="tenant-a", env="sim",
        providers_json=PROVIDERS, aliases_json=ALIASES)
    await db_session.commit()
    second = await import_json_registry(
        db_session, tenant_id="tenant-a", env="sim",
        providers_json=PROVIDERS, aliases_json=ALIASES)
    await db_session.commit()

    assert first.created_providers == 1
    assert first.created_models == 3  # gpt-4o, provider alias, global alias
    assert first.created_versions == 3
    assert second.created_providers == 0
    assert second.updated_providers == 1
    assert second.created_models == 0
    assert second.updated_models == 3
    assert second.created_versions == 0

    provider = await db_session.scalar(select(ModelProvider).where(
        ModelProvider.tenant_id == "tenant-a", ModelProvider.env == "sim"))
    assert provider.config["secret_ref"]
    assert "api_key" not in provider.config
    assert "sk-must-never-be-stored" not in json.dumps(provider.config)

    model = await db_session.scalar(select(Model).where(
        Model.tenant_id == "tenant-a", Model.env == "sim",
        Model.name == "default"))
    assert model.metadata_json["model_ref"] == "fast"
    assert model.metadata_json["provider_name"] == "openai"
    versions = (await db_session.scalars(select(ModelVersion).where(
        ModelVersion.tenant_id == "tenant-a", ModelVersion.env == "sim"
    ))).all()
    assert len(versions) == 3
    assert {(v.version, v.status, v.is_routable) for v in versions} == {
        (1, "draft", False)}


async def test_json_registry_drift_is_detected_without_mutating_source(db_session):
    await import_json_registry(
        db_session, tenant_id="tenant-b", env="prod",
        providers_json=PROVIDERS, aliases_json=ALIASES)
    await db_session.commit()

    in_sync = await detect_registry_drift(
        db_session, tenant_id="tenant-b", env="prod",
        providers_json=PROVIDERS, aliases_json=ALIASES)
    assert in_sync.in_sync
    assert in_sync.missing_versions == ()

    changed = json.dumps({"default": "gpt-4o"})
    drift = await detect_registry_drift(
        db_session, tenant_id="tenant-b", env="prod",
        providers_json=PROVIDERS, aliases_json=changed)
    assert not drift.in_sync
    assert drift.changed_providers == ("openai",)
    assert "default" in drift.changed_models
    assert json.loads(PROVIDERS)[0]["api_key"] == "sk-must-never-be-stored"


async def test_import_requires_tenant_and_environment(db_session):
    with pytest.raises(ModelRegistryImportError, match="tenant_id and env"):
        await import_json_registry(db_session, tenant_id="", env="sim",
                                   providers_json="[]", aliases_json="{}")


class _Registry:
    async def resolve(self, model, **_kwargs):
        if model == "broken":
            raise RuntimeError("registry offline")
        return {"model_ref": "gpt-4o-2024-08-06"}


class _NotAdmittedRegistry:
    async def resolve(self, model, **_kwargs):
        raise ModelNotAdmittedError(f"{model} not admitted")


@pytest.mark.asyncio
async def test_router_registry_gray_path_and_json_fallback(monkeypatch, caplog):
    from thor_platform.config import settings

    router = ModelRouter.__new__(ModelRouter)
    router.aliases = {"default": "gpt-4o", "broken": "json-model"}
    router.registry = _Registry()
    monkeypatch.setattr(settings, "MODEL_REGISTRY_ENABLED", True)

    assert await router._resolve_model("default", tenant_id="t1", env="sim") == (
        "gpt-4o-2024-08-06")
    with caplog.at_level("WARNING", logger="model-router"):
        assert await router._resolve_model("broken", tenant_id="t1", env="sim") == (
            "json-model")
    assert "using JSON source" in caplog.text

    monkeypatch.setattr(settings, "MODEL_REGISTRY_ENABLED", False)
    assert await router._resolve_model("default") == "gpt-4o"


@pytest.mark.asyncio
async def test_router_refuses_json_fallback_for_registry_model_not_admitted(
        monkeypatch):
    from thor_platform.config import settings

    router = ModelRouter.__new__(ModelRouter)
    router.aliases = {"default": "gpt-4o"}
    router.registry = _NotAdmittedRegistry()
    monkeypatch.setattr(settings, "MODEL_REGISTRY_ENABLED", True)
    with pytest.raises(ModelNotAdmittedError):
        await router._resolve_model("default", tenant_id="t1", env="sim")


@pytest.mark.asyncio
async def test_registry_resolver_requires_admitted_version_then_resolves(db_session):
    await import_json_registry(
        db_session, tenant_id="tenant-c", env="sim",
        providers_json=PROVIDERS, aliases_json=ALIASES)
    await db_session.commit()

    @asynccontextmanager
    async def factory():
        yield db_session

    resolver = RegistryModelResolver(factory, tenant_id="tenant-c", env="sim")
    with pytest.raises(ModelNotAdmittedError):
        await resolver.resolve("default")

    version = await db_session.scalar(select(ModelVersion).where(
        ModelVersion.tenant_id == "tenant-c", ModelVersion.env == "sim",
        ModelVersion.model_ref == "fast"))
    ModelAdmissionService().admit(
        version,
        eval_suite=SimpleNamespace(id="suite-c"),
        benchmarks=[BenchmarkEvidence(
            eval_suite_id="suite-c", benchmark_name="smoke",
            metric_name="accuracy", passed=True, score=1.0, threshold=0.9,
            evidence={"run": "smoke-c"}, tenant_id="tenant-c", env="sim")],
    )
    deployment = ModelDeployment(
        model_version_id=version.id, tenant_id="tenant-c", env="sim",
        version=1, name="default-v1", status="registered",
        routing_weight=1.0)
    db_session.add(deployment)
    await db_session.flush()
    deployment_service = ModelDeploymentService(deployment, version)
    deployment_service.advance("evaluated")
    deployment_service.advance("shadow")
    deployment_service.advance("serving")
    await db_session.commit()
    assert await resolver.resolve("default") == "fast"

    version_v2 = ModelVersion(
        model_id=version.model_id, tenant_id="tenant-c", env="sim", version=2,
        model_ref="fast-v2", status="evaluated", is_routable=True,
        lineage={"source": "admission-c"})
    db_session.add(version_v2)
    await db_session.flush()
    deployment_v2 = ModelDeployment(
        model_version_id=version_v2.id, tenant_id="tenant-c", env="sim",
        version=2, name="default-v2", status="registered",
        routing_weight=1.0)
    db_session.add(deployment_v2)
    await db_session.flush()
    deployment_v2_service = ModelDeploymentService(deployment_v2, version_v2)
    deployment_v2_service.advance("evaluated")
    deployment_v2_service.advance("shadow")
    deployment_v2_service.advance("serving")
    deployment_service.advance("retired")
    await db_session.commit()
    assert await resolver.resolve("default") == "fast-v2"


def test_router_lazily_wires_registry_when_gray_path_is_enabled(monkeypatch):
    from thor_platform.config import settings
    from thor.governance.model_registry_adapter import RegistryModelResolver

    monkeypatch.setattr(settings, "MODEL_REGISTRY_ENABLED", True)
    router = ModelRouter()
    assert isinstance(router.registry, RegistryModelResolver)
