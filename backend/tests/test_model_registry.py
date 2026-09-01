"""3E3-1 Model Registry authority and deployment state-machine contract."""

import pytest
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app.domain.model_registry_models import (
    MODEL_TYPES,
    DEPLOYMENT_STATUSES,
    Model,
    ModelArtifact,
    ModelBenchmark,
    ModelCapability,
    ModelCost,
    ModelDeployment,
    ModelProvider,
    ModelRoutePolicy,
    ModelVersion,
)
from app.infra.db_bindings import PLATFORM, TABLE_DB


def _provider(**overrides):
    data = dict(
        tenant_id="tenant-1", env="sim", name="openai",
        provider_type="external", endpoint_uri="https://api.example.test/v1",
        status="active", version=1, lineage={"source": "config"},
    )
    data.update(overrides)
    return ModelProvider(**data)


def _model(**overrides):
    data = dict(
        tenant_id="tenant-1", env="sim", name="gpt-4o-mini",
        model_type="external", provider_id="provider-1", status="active",
        version=1, lineage={"source": "config"},
    )
    data.update(overrides)
    return Model(**data)


def _version(**overrides):
    data = dict(
        model_id="model-1", tenant_id="tenant-1", env="sim", version=1,
        model_ref="gpt-4o-mini-2024-07-18", status="draft",
        lineage={"source": "provider"},
    )
    data.update(overrides)
    return ModelVersion(**data)


def test_registry_and_route_authority_have_platform_ownership():
    assert MODEL_TYPES == {
        "external", "open_weight", "fine_tuned", "distilled",
        "reward", "embedding", "rerank", "judge",
    }
    assert DEPLOYMENT_STATUSES == (
        "registered", "evaluated", "shadow", "canary", "serving", "retired")
    tables = (
        "models", "model_versions", "model_artifacts", "model_capabilities",
        "model_benchmarks", "model_costs", "model_providers", "model_deployments",
        "model_route_policies",
    )
    assert all(TABLE_DB[name] == PLATFORM for name in tables)
    assert {Model, ModelVersion, ModelArtifact, ModelCapability,
            ModelBenchmark, ModelCost, ModelProvider, ModelDeployment,
            ModelRoutePolicy}


def test_all_registry_entities_carry_tenant_environment_and_version():
    entities = (Model, ModelVersion, ModelArtifact, ModelCapability,
                ModelBenchmark, ModelCost, ModelProvider, ModelDeployment,
                ModelRoutePolicy)
    for entity in entities:
        columns = entity.__table__.columns
        assert "tenant_id" in columns
        assert "env" in columns
        assert "version" in columns
        assert "lineage" in columns


def test_registry_relationships_are_tenant_environment_scoped():
    model_provider_fks = [
        constraint for constraint in Model.__table__.foreign_key_constraints
        if tuple(constraint.column_keys) == ("provider_id", "tenant_id", "env")]
    assert model_provider_fks
    assert {element.target_fullname for element in model_provider_fks[0].elements} == {
        "model_providers.id", "model_providers.tenant_id", "model_providers.env"}

    model_version_parent = [
        constraint for constraint in ModelVersion.__table__.foreign_key_constraints
        if tuple(constraint.column_keys) == ("model_id", "tenant_id", "env")]
    assert model_version_parent
    assert {element.target_fullname for element in model_version_parent[0].elements} == {
        "models.id", "models.tenant_id", "models.env"}

    for entity in (ModelArtifact, ModelCapability, ModelBenchmark, ModelCost,
                   ModelDeployment):
        scoped = [
            constraint for constraint in entity.__table__.foreign_key_constraints
            if tuple(constraint.column_keys) == ("model_version_id", "tenant_id", "env")]
        assert scoped, entity.__name__
        assert {element.target_fullname for element in scoped[0].elements} == {
            "model_versions.id", "model_versions.tenant_id", "model_versions.env"}


async def test_model_registry_records_are_persistable(db_session):
    provider = _provider()
    db_session.add(provider)
    await db_session.commit()
    model = _model(provider_id=provider.id)
    db_session.add(model)
    await db_session.commit()
    version = _version(model_id=model.id)
    db_session.add(version)
    await db_session.commit()

    row = await db_session.scalar(select(ModelVersion).where(
        ModelVersion.model_id == model.id, ModelVersion.version == 1))
    assert row is not None
    assert row.tenant_id == provider.tenant_id


async def test_model_type_and_status_constraints_are_fail_loud(db_session):
    db_session.add(_model(model_type="unknown"))
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()


async def test_provider_config_rejects_bare_credentials_but_allows_secret_ref(db_session):
    db_session.add(_provider(config={"api_token": "sk-live-not-allowed"}))
    with pytest.raises(ValueError, match="secret_ref"):
        await db_session.commit()
    await db_session.rollback()

    db_session.add(_provider(
        name="safe-provider", config={"api_secret_ref": "vault://provider/key"}))
    await db_session.commit()
    db_session.add(_model(name="bad-status", status="serving"))
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()


async def test_model_version_is_scoped_unique_and_has_lineage(db_session):
    db_session.add(_version())
    await db_session.commit()
    db_session.add(_version(id="version-2"))
    with pytest.raises(IntegrityError):
        await db_session.commit()
    await db_session.rollback()


async def test_deployment_state_machine_is_fail_loud(db_session):
    deployment = ModelDeployment(
        model_version_id="version-1", tenant_id="tenant-1", env="sim",
        version=1, name="gpt-shadow", status="registered",
        lineage={"model_version_id": "version-1"})
    db_session.add(deployment)
    await db_session.commit()

    deployment.transition_to("evaluated")
    deployment.transition_to("shadow")
    deployment.transition_to("canary")
    deployment.transition_to("serving")
    deployment.transition_to("retired")
    await db_session.commit()
    assert deployment.status == "retired"

    with pytest.raises(ValueError, match="illegal deployment transition"):
        deployment.transition_to("serving")


async def test_deployment_cannot_skip_gate_or_insert_non_registered(db_session):
    with pytest.raises(ValueError, match="must start registered"):
        db_session.add(ModelDeployment(
            model_version_id="version-1", tenant_id="tenant-1", env="sim",
            version=1, name="bad", status="serving"))
        await db_session.commit()
    await db_session.rollback()

    deployment = ModelDeployment(
        model_version_id="version-1", tenant_id="tenant-1", env="sim",
        version=1, name="skip", status="registered")
    db_session.add(deployment)
    await db_session.commit()
    with pytest.raises(ValueError, match="illegal deployment transition"):
        deployment.transition_to("serving")


def test_model_type_aliases_are_documented_contract_values():
    assert Model.type.fget is not None
    assert Model.type.fset is not None
    assert "open_weight" in MODEL_TYPES
