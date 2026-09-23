"""Creation-time identity ledger for local Agent and Workflow executions."""

from __future__ import annotations

from sqlalchemy import select

from thor.domain.models import ExecutionInvocation
from thor_platform.db_base import uid


class InvocationIdentityError(ValueError):
    """Raised before a contradictory Invocation row can be persisted."""


_TARGET_FOR_EXECUTION = {
    "run": "agent",
    "workflow_run": "workflow",
}


def _required_text(name: str, value: str) -> str:
    value = str(value or "").strip()
    if not value:
        raise InvocationIdentityError(f"{name} is required")
    return value


def _validate_execution_identity(*, execution_kind: str, execution_id: str,
                                 target_kind: str, target_id: str,
                                 target_version: str,
                                 definition_digest: str) -> tuple[str, ...]:
    execution_kind = _required_text("execution kind", execution_kind)
    target_kind = _required_text("target kind", target_kind)
    expected_target = _TARGET_FOR_EXECUTION.get(execution_kind)
    if expected_target is None:
        raise InvocationIdentityError(
            f"unsupported execution kind: {execution_kind}")
    if target_kind != expected_target:
        raise InvocationIdentityError(
            f"execution kind {execution_kind} requires target kind "
            f"{expected_target}")
    return (
        execution_kind,
        _required_text("execution id", execution_id),
        target_kind,
        _required_text("target id", target_id),
        _required_text("target version", target_version),
        _required_text("definition digest", definition_digest),
    )


async def invocation_depth(
        db, *, tenant_id: str, invocation_id: str,
        max_nodes: int = 1024) -> int:
    """Return parent-edge depth after validating one tenant-scoped root.

    Invocation rows are immutable in normal operation. This traversal still
    treats the database as untrusted durable input so corrupted historical
    chains cannot authorize a new delegation.
    """
    tenant_id = _required_text("tenant id", tenant_id)
    current_id = _required_text("invocation id", invocation_id)
    if (isinstance(max_nodes, bool) or not isinstance(max_nodes, int)
            or max_nodes < 1):
        raise InvocationIdentityError(
            "invocation traversal limit must be a positive integer")

    expected_root = None
    visited: set[str] = set()
    depth = 0
    while True:
        if current_id in visited:
            raise InvocationIdentityError("invocation lineage contains a cycle")
        if len(visited) >= max_nodes:
            raise InvocationIdentityError(
                "invocation lineage exceeds traversal limit")
        visited.add(current_id)
        row = await db.scalar(select(ExecutionInvocation).where(
            ExecutionInvocation.id == current_id,
            ExecutionInvocation.tenant_id == tenant_id,
        ))
        if row is None:
            raise InvocationIdentityError(
                "invocation lineage parent is missing")
        if expected_root is None:
            expected_root = _required_text(
                "root invocation id", row.root_invocation_id)
        elif row.root_invocation_id != expected_root:
            raise InvocationIdentityError(
                "invocation lineage has inconsistent roots")

        if row.parent_invocation_id is None:
            if row.id != expected_root or row.root_invocation_id != row.id:
                raise InvocationIdentityError(
                    "invocation lineage does not terminate at its root")
            return depth
        current_id = _required_text(
            "parent invocation id", row.parent_invocation_id)
        depth += 1


class InvocationService:
    """Creates immutable Invocation rows without taking over execution state."""

    @staticmethod
    async def _assert_execution_unused(db, *, tenant_id: str,
                                       execution_kind: str,
                                       execution_id: str) -> None:
        existing = await db.scalar(
            select(ExecutionInvocation.id).where(
                ExecutionInvocation.tenant_id == tenant_id,
                ExecutionInvocation.execution_kind == execution_kind,
                ExecutionInvocation.execution_id == execution_id,
            )
        )
        if existing:
            raise InvocationIdentityError(
                "an invocation already exists for this execution")

    @classmethod
    async def create_root(
            cls, db, *, tenant_id: str, execution_kind: str,
            execution_id: str, application_id: str, environment: str,
            task_revision: int, target_kind: str, target_id: str,
            target_version: str, definition_digest: str,
            callsite_id: str = "", iteration_path: str = "",
    ) -> ExecutionInvocation:
        tenant_id = _required_text("tenant id", tenant_id)
        (execution_kind, execution_id, target_kind, target_id,
         target_version, definition_digest) = _validate_execution_identity(
             execution_kind=execution_kind,
             execution_id=execution_id,
             target_kind=target_kind,
             target_id=target_id,
             target_version=target_version,
             definition_digest=definition_digest,
         )
        if not isinstance(task_revision, int) or task_revision < 0:
            raise InvocationIdentityError(
                "task revision must be a non-negative integer")
        await cls._assert_execution_unused(
            db, tenant_id=tenant_id, execution_kind=execution_kind,
            execution_id=execution_id)

        invocation_id = uid()
        row = ExecutionInvocation(
            id=invocation_id,
            tenant_id=tenant_id,
            root_invocation_id=invocation_id,
            execution_kind=execution_kind,
            execution_id=execution_id,
            application_id=str(application_id or ""),
            environment=str(environment or ""),
            task_revision=task_revision,
            target_kind=target_kind,
            target_id=target_id,
            target_version=target_version,
            definition_digest=definition_digest,
            callsite_id=str(callsite_id or ""),
            iteration_path=str(iteration_path or ""),
        )
        db.add(row)
        await db.flush()
        return row

    @classmethod
    async def create_child(
            cls, db, *, parent_invocation_id: str, tenant_id: str,
            parent_execution_kind: str, parent_execution_id: str,
            execution_kind: str, execution_id: str, target_kind: str,
            target_id: str, target_version: str, definition_digest: str,
            callsite_id: str = "", iteration_path: str = "",
    ) -> ExecutionInvocation:
        parent_invocation_id = _required_text(
            "parent invocation id", parent_invocation_id)
        tenant_id = _required_text("tenant id", tenant_id)
        parent = await db.get(ExecutionInvocation, parent_invocation_id)
        if parent is None:
            raise InvocationIdentityError("parent invocation does not exist")
        if parent.tenant_id != tenant_id:
            raise InvocationIdentityError(
                "parent invocation tenant does not match")
        if (parent.execution_kind != parent_execution_kind
                or parent.execution_id != parent_execution_id):
            raise InvocationIdentityError(
                "parent execution does not match parent invocation")
        (execution_kind, execution_id, target_kind, target_id,
         target_version, definition_digest) = _validate_execution_identity(
             execution_kind=execution_kind,
             execution_id=execution_id,
             target_kind=target_kind,
             target_id=target_id,
             target_version=target_version,
             definition_digest=definition_digest,
         )
        await cls._assert_execution_unused(
            db, tenant_id=tenant_id, execution_kind=execution_kind,
            execution_id=execution_id)

        row = ExecutionInvocation(
            id=uid(),
            tenant_id=tenant_id,
            root_invocation_id=parent.root_invocation_id,
            parent_invocation_id=parent.id,
            execution_kind=execution_kind,
            execution_id=execution_id,
            application_id=parent.application_id,
            environment=parent.environment,
            task_revision=parent.task_revision,
            target_kind=target_kind,
            target_id=target_id,
            target_version=target_version,
            definition_digest=definition_digest,
            callsite_id=str(callsite_id or ""),
            iteration_path=str(iteration_path or ""),
        )
        db.add(row)
        await db.flush()
        return row
