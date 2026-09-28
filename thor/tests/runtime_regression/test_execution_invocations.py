import pytest

from thor.domain.models import ExecutionInvocation, Run, WorkflowRun

try:
    from thor.execution.invocations import (
        InvocationIdentityError,
        InvocationService,
    )
except ImportError:
    InvocationIdentityError = None
    InvocationService = None


def _service_is_available() -> None:
    assert InvocationService is not None, (
        "M0 InvocationService must exist before local executions can have "
        "stable, validated lineage"
    )


def test_invocation_model_indexes_match_migration_contract() -> None:
    assert {index.name for index in ExecutionInvocation.__table__.indexes} == {
        "ix_execution_invocations_tenant_root",
        "ix_execution_invocations_parent",
        "ix_execution_invocations_execution",
    }
    assert all(
        tuple(index.columns.keys()) != ("invocation_id",)
        for table in (Run.__table__, WorkflowRun.__table__)
        for index in table.indexes
    )


@pytest.mark.asyncio
async def test_create_root_binds_invocation_to_its_own_lineage(db_session) -> None:
    _service_is_available()

    row = await InvocationService.create_root(
        db_session,
        tenant_id="tenant-a",
        execution_kind="run",
        execution_id="run-1",
        application_id="application-a",
        environment="test",
        task_revision=3,
        target_kind="agent",
        target_id="agent-a",
        target_version="v7",
        definition_digest="sha256:agent-a-v7",
    )

    assert row.root_invocation_id == row.id
    assert row.parent_invocation_id is None
    assert row.execution_kind == "run"
    assert row.execution_id == "run-1"
    assert row.application_id == "application-a"
    assert row.task_revision == 3


@pytest.mark.asyncio
async def test_create_child_inherits_protected_lineage_from_parent(
    db_session,
) -> None:
    _service_is_available()

    parent = await InvocationService.create_root(
        db_session,
        tenant_id="tenant-a",
        execution_kind="run",
        execution_id="run-1",
        application_id="application-a",
        environment="test",
        task_revision=3,
        target_kind="agent",
        target_id="agent-a",
        target_version="v7",
        definition_digest="sha256:agent-a-v7",
    )
    child = await InvocationService.create_child(
        db_session,
        parent_invocation_id=parent.id,
        tenant_id="tenant-a",
        parent_execution_kind="run",
        parent_execution_id="run-1",
        execution_kind="workflow_run",
        execution_id="workflow-run-1",
        target_kind="workflow",
        target_id="workflow-a",
        target_version="v2",
        definition_digest="sha256:workflow-a-v2",
        callsite_id="tool:trigger_workflow",
    )

    assert child.parent_invocation_id == parent.id
    assert child.root_invocation_id == parent.id
    assert child.application_id == parent.application_id
    assert child.environment == parent.environment
    assert child.task_revision == parent.task_revision


@pytest.mark.asyncio
async def test_create_child_rejects_cross_tenant_and_wrong_parent_execution(
    db_session,
) -> None:
    _service_is_available()

    parent = await InvocationService.create_root(
        db_session,
        tenant_id="tenant-a",
        execution_kind="run",
        execution_id="run-1",
        application_id="application-a",
        environment="test",
        task_revision=3,
        target_kind="agent",
        target_id="agent-a",
        target_version="v7",
        definition_digest="sha256:agent-a-v7",
    )

    with pytest.raises(InvocationIdentityError, match="tenant"):
        await InvocationService.create_child(
            db_session,
            parent_invocation_id=parent.id,
            tenant_id="tenant-b",
            parent_execution_kind="run",
            parent_execution_id="run-1",
            execution_kind="workflow_run",
            execution_id="workflow-run-1",
            target_kind="workflow",
            target_id="workflow-a",
            target_version="v2",
            definition_digest="sha256:workflow-a-v2",
        )

    with pytest.raises(InvocationIdentityError, match="parent execution"):
        await InvocationService.create_child(
            db_session,
            parent_invocation_id=parent.id,
            tenant_id="tenant-a",
            parent_execution_kind="run",
            parent_execution_id="run-other",
            execution_kind="workflow_run",
            execution_id="workflow-run-1",
            target_kind="workflow",
            target_id="workflow-a",
            target_version="v2",
            definition_digest="sha256:workflow-a-v2",
        )
