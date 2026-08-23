"""3E5-2 full Model/Dataset/Training lineage and five questions."""

import pytest

from app.domain.lineage_models import EdgeType
from agent.intelligence.lineage import record_edge
from agent.intelligence.training.lineage import (
    FullLineageError,
    model_datasets,
    model_samples,
    model_trajectories,
    record_full_lineage,
    sample_models,
    trajectory_models,
)


def test_training_lineage_edge_types_are_explicit_and_unique():
    edge_types = (
        EdgeType.MODEL_VERSION_TO_TRAINING_RUN,
        EdgeType.TRAINING_RUN_TO_DATASET_VERSION,
        EdgeType.DATASET_VERSION_TO_SAMPLE,
        EdgeType.SAMPLE_TO_TRAJECTORY,
    )
    assert all(edge_type in EdgeType.ALL for edge_type in edge_types)
    assert len(EdgeType.ALL) == len(set(EdgeType.ALL))


async def _chain(session, tenant_id="tenant-a"):
    return await record_full_lineage(
        session, tenant_id=tenant_id,
        model_version_id="model-v1", training_run_id="training-r1",
        dataset_version_id="dataset-v1",
        samples={"sample-1": "trajectory-1", "sample-2": "trajectory-2"})


async def test_full_lineage_writes_idempotently_and_answers_five_questions(db_session):
    first = await _chain(db_session)
    assert first.created == 6
    assert first.duplicate == 0
    second = await _chain(db_session)
    assert second.created == 0
    assert second.duplicate == 6

    assert await model_datasets(
        db_session, model_version_id="model-v1", tenant_id="tenant-a") == [
            "dataset-v1"]
    assert await model_samples(
        db_session, model_version_id="model-v1", tenant_id="tenant-a") == [
            "sample-1", "sample-2"]
    assert await model_trajectories(
        db_session, model_version_id="model-v1", tenant_id="tenant-a") == [
            "trajectory-1", "trajectory-2"]
    assert await sample_models(
        db_session, sample_id="sample-1", tenant_id="tenant-a") == ["model-v1"]
    assert await trajectory_models(
        db_session, trajectory_id="trajectory-2", tenant_id="tenant-a") == [
            "model-v1"]


async def test_full_lineage_tenant_isolation_and_required_scope(db_session):
    await _chain(db_session, tenant_id="tenant-a")
    await _chain(db_session, tenant_id="tenant-b")
    assert await model_samples(
        db_session, model_version_id="model-v1", tenant_id="tenant-a") == [
            "sample-1", "sample-2"]
    assert await model_samples(
        db_session, model_version_id="model-v1", tenant_id="unknown") == []
    with pytest.raises(FullLineageError, match="tenant_id"):
        await model_samples(db_session, model_version_id="model-v1", tenant_id="")
    with pytest.raises(FullLineageError, match="unsupported env"):
        await model_samples(
            db_session, model_version_id="model-v1", tenant_id="tenant-a",
            env="staging")


async def test_lineage_traversal_is_cycle_safe(db_session):
    await _chain(db_session)
    # A malformed reverse-looking edge must not cause an unbounded walk.  The
    # visited-node set also makes duplicate paths deterministic.
    await record_edge(
        db_session, tenant_id="tenant-a", src_type="model_version",
        src_id="model-v1", dst_type="training_run", dst_id="training-r1",
        edge_type=EdgeType.MODEL_VERSION_TO_TRAINING_RUN)
    assert await model_trajectories(
        db_session, model_version_id="model-v1", tenant_id="tenant-a") == [
            "trajectory-1", "trajectory-2"]


async def test_env_scope_fails_closed_for_unknown_endpoints(db_session):
    with pytest.raises(FullLineageError, match="not in tenant/env scope"):
        await record_full_lineage(
            db_session, tenant_id="tenant-a", env="sim",
            model_version_id="model-v1", training_run_id="training-r1",
            dataset_version_id="dataset-v1", samples={"sample-1": "trajectory-1"})
