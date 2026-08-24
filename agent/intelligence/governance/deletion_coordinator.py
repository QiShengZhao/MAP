"""Durable, restart-safe local coordinator for the 3H5 deletion seams.

This is deliberately an orchestration boundary, not an infrastructure client.
Every physical action remains behind an injected layer authority.  The only
durable state written here is the existing request ledger's bounded,
secret-free layer receipt summary.  Consequently a local/fake authority test
does not constitute evidence of a real PG, object-store, Doris, or Registry
deletion.
"""
from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, fields
from typing import Any

from agent.intelligence.dataset.deletion_execution import (
    DatasetDeletionExecutionRequest,
)
from agent.intelligence.governance.deletion_ledger import (
    LAYERS,
    DeletionLayerReceipt,
    DeletionLedgerError,
    DeletionRequest,
    DeletionRequestLedger,
    DeletionRequestView,
)
from agent.intelligence.governance.deletion_ledger_bridge import (
    DeletionLedgerBridge,
    DeletionLedgerBridgeError,
)
from agent.intelligence.governance.doris_deletion import DorisDeletionRequest
from agent.intelligence.governance.raw_lake_deletion import RawLakeDeletionRequest


class DeletionCoordinatorError(ValueError):
    """A layer plan or injected authority does not satisfy the narrow contract."""


def _exact_dataclass(value: object, expected_type: type) -> bool:
    """Reject monkeypatched request instances and undeclared caller data."""
    return (type(value) is expected_type
            and set(vars(value)) == {field.name for field in fields(expected_type)})


def _canonical_root(value: object) -> DeletionRequest:
    if not _exact_dataclass(value, DeletionRequest):
        raise DeletionCoordinatorError("deletion request is untrusted")
    try:
        canonical = DeletionRequest(
            request_id=value.request_id, tenant_id=value.tenant_id, env=value.env,
            scope=value.scope, approval_ref=value.approval_ref)
    except (DeletionLedgerError, AttributeError, TypeError):
        raise DeletionCoordinatorError("deletion request is invalid") from None
    if value != canonical:
        raise DeletionCoordinatorError("deletion request is invalid")
    return canonical


def _canonical_raw(value: object, root: DeletionRequest) -> RawLakeDeletionRequest:
    if not _exact_dataclass(value, RawLakeDeletionRequest):
        raise DeletionCoordinatorError("Raw Lake request is untrusted")
    try:
        canonical = RawLakeDeletionRequest(
            request_id=value.request_id, tenant_id=value.tenant_id, env=value.env,
            approval_tenant_id=value.approval_tenant_id,
            approval_authority=value.approval_authority,
            approval_version=value.approval_version, approved_at=value.approved_at,
            ledger_request_fingerprint=value.ledger_request_fingerprint)
    except (ValueError, AttributeError, TypeError):
        raise DeletionCoordinatorError("Raw Lake request is invalid") from None
    if value != canonical or (
            canonical.request_id != root.request_id
            or canonical.tenant_id != root.tenant_id
            or canonical.env != root.env
            or canonical.approval_tenant_id != root.tenant_id
            or canonical.ledger_request_fingerprint != root.fingerprint):
        raise DeletionCoordinatorError("Raw Lake request scope conflicts with ledger request")
    return canonical


def _canonical_doris(value: object, root: DeletionRequest) -> DorisDeletionRequest:
    if not _exact_dataclass(value, DorisDeletionRequest):
        raise DeletionCoordinatorError("Doris request is untrusted")
    try:
        canonical = DorisDeletionRequest(
            request_id=value.request_id, tenant_id=value.tenant_id, env=value.env,
            authority_tenant_id=value.authority_tenant_id,
            authority_version=value.authority_version,
            requested_at=value.requested_at,
            ledger_request_fingerprint=value.ledger_request_fingerprint)
    except (ValueError, AttributeError, TypeError):
        raise DeletionCoordinatorError("Doris request is invalid") from None
    if value != canonical or (
            canonical.request_id != root.request_id
            or canonical.tenant_id != root.tenant_id
            or canonical.env != root.env
            or canonical.authority_tenant_id != root.tenant_id
            or canonical.ledger_request_fingerprint != root.fingerprint):
        raise DeletionCoordinatorError("Doris request scope conflicts with ledger request")
    return canonical


def _canonical_dataset(value: object, root: DeletionRequest) -> DatasetDeletionExecutionRequest:
    if not _exact_dataclass(value, DatasetDeletionExecutionRequest):
        raise DeletionCoordinatorError("Dataset request is untrusted")
    try:
        canonical = DatasetDeletionExecutionRequest(
            request_id=value.request_id,
            ledger_request_fingerprint=value.ledger_request_fingerprint,
            tenant_id=value.tenant_id, env=value.env, dataset_id=value.dataset_id,
            dataset_version_id=value.dataset_version_id, version=value.version)
    except (ValueError, AttributeError, TypeError):
        raise DeletionCoordinatorError("Dataset request is invalid") from None
    if value != canonical or (
            canonical.request_id != root.request_id
            or canonical.tenant_id != root.tenant_id
            or canonical.env != root.env
            or canonical.ledger_request_fingerprint != root.fingerprint):
        raise DeletionCoordinatorError("Dataset request scope conflicts with ledger request")
    return canonical


@dataclass(frozen=True)
class FourLayerDeletionRequest:
    """One immutable root request plus the exact layer authority requests.

    Raw Lake and Doris each carry their own approval-tenant evidence.  Dataset
    eligibility is independently re-read by its authority; this coordinator
    merely binds that execution request to the same root ledger fingerprint.
    """

    request: DeletionRequest
    raw_lake: RawLakeDeletionRequest
    doris: DorisDeletionRequest
    dataset: DatasetDeletionExecutionRequest

    def validated(self) -> "FourLayerDeletionRequest":
        """Rebuild all request types on every delivery/replay before execution."""
        root = _canonical_root(self.request)
        return FourLayerDeletionRequest(
            request=root,
            raw_lake=_canonical_raw(self.raw_lake, root),
            doris=_canonical_doris(self.doris, root),
            dataset=_canonical_dataset(self.dataset, root))


@dataclass(frozen=True)
class DeletionCoordinatorResult:
    """Secret-free view of a delivery attempt; no raw exception is retained."""

    request_id: str
    tenant_id: str
    env: str
    status: str
    retryable: bool
    failed_layer: str | None
    view: DeletionRequestView


def _failure_summary(layer: str) -> str:
    """Stable failure evidence permits retry without persisting exception data."""
    value = json.dumps(
        {"layer": layer, "outcome": "not_completed"},
        sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


class FourLayerDeletionCoordinator:
    """Run PG → Raw Lake → Doris → Dataset with ledger-backed resumption.

    It intentionally creates neither a database/object-store/Doris client nor
    an executor.  An authority must be injected for every layer, which keeps
    production credentials and actual I/O outside this local coordinator.
    """

    def __init__(
        self, *, ledger: DeletionRequestLedger, pg_authority: Any,
        raw_lake_authority: Any, doris_authority: Any, dataset_authority: Any,
    ) -> None:
        if not isinstance(ledger, DeletionRequestLedger):
            raise DeletionCoordinatorError("DeletionRequestLedger is required")
        authorities = (pg_authority, raw_lake_authority, doris_authority, dataset_authority)
        if not all(callable(getattr(authority, "execute", None)) for authority in authorities):
            raise DeletionCoordinatorError("each deletion authority requires execute")
        self._ledger = ledger
        self._bridge = DeletionLedgerBridge(ledger)
        self._authorities = {
            "pg": pg_authority,
            "lake": raw_lake_authority,
            "doris": doris_authority,
            "dataset": dataset_authority,
        }

    @staticmethod
    def _result(view: DeletionRequestView, *, failed_layer: str | None = None
                ) -> DeletionCoordinatorResult:
        return DeletionCoordinatorResult(
            request_id=view.request_id, tenant_id=view.tenant_id, env=view.env,
            status=view.status, retryable=view.retryable, failed_layer=failed_layer,
            view=view)

    async def _record_not_completed(self, request: DeletionRequest, layer: str
                                    ) -> DeletionRequestView:
        summary = _failure_summary(layer)
        return await self._ledger.record(request, DeletionLayerReceipt(
            layer=layer, state="failed", receipt_id=f"{layer}-not-completed",
            summary_sha256=summary, request_id=request.request_id,
            tenant_id=request.tenant_id, env=request.env,
            request_fingerprint=request.fingerprint))

    @staticmethod
    def _layer_request(plan: FourLayerDeletionRequest, layer: str) -> object:
        return {
            "pg": plan.request,
            "lake": plan.raw_lake,
            "doris": plan.doris,
            "dataset": plan.dataset,
        }[layer]

    async def _record_completed(self, layer: str, request: DeletionRequest,
                                result: object) -> DeletionRequestView:
        if layer == "pg":
            return await self._bridge.record_pg(request, result)
        if layer == "lake":
            return await self._bridge.record_lake(request, result)
        if layer == "doris":
            return await self._bridge.record_doris(request, result)
        return await self._bridge.record_dataset(request, result)

    async def execute(self, delivery: FourLayerDeletionRequest) -> DeletionCoordinatorResult:
        """Execute the first incomplete layer only after all predecessors prove done.

        A partial/error/malformed result is converted to a deterministic failed
        layer state and stops this delivery.  A later delivery can replace that
        failed state only with a bridge-verified completed receipt; the ledger
        is therefore the restart boundary and sole source of ``completed``.
        """
        if not _exact_dataclass(delivery, FourLayerDeletionRequest):
            raise DeletionCoordinatorError("FourLayerDeletionRequest is required")
        plan = delivery.validated()
        request = plan.request
        view = await self._ledger.schedule(request)

        for index, layer in enumerate(LAYERS):
            # Revalidate all authority-bound scope just before every layer.
            # This catches in-memory request tampering between deliveries too.
            plan = plan.validated()
            request = plan.request
            view = await self._ledger.schedule(request)
            predecessor_states = [view.layers[name].state for name in LAYERS[:index]]
            if any(state != "completed" for state in predecessor_states):
                # The ledger should only reach this state after a prior failed
                # layer.  Do not run out of order even if its rows were edited.
                return self._result(view, failed_layer=LAYERS[index - 1] if index else None)
            if view.layers[layer].state == "completed":
                continue

            try:
                result = await self._authorities[layer].execute(
                    self._layer_request(plan, layer))
                view = await self._record_completed(layer, request, result)
            except DeletionLedgerError:
                # Immutable request/receipt conflicts are integrity violations,
                # not retryable operational failures: fail loud for callers.
                raise
            except DeletionLedgerBridgeError:
                # A malformed, partial, or cross-scope authority result never
                # becomes completion evidence.  Preserve only the fixed layer
                # failure marker, never the raw receipt or exception detail.
                view = await self._record_not_completed(request, layer)
                return self._result(view, failed_layer=layer)
            except Exception:
                view = await self._record_not_completed(request, layer)
                return self._result(view, failed_layer=layer)

            if view.layers[layer].state != "completed":  # defensive ledger invariant
                view = await self._record_not_completed(request, layer)
                return self._result(view, failed_layer=layer)

        # The ledger computes completed only when all four records are completed.
        final = await self._ledger.schedule(request)
        if final.status != "completed":
            return self._result(final, failed_layer=next(
                (layer for layer in LAYERS if final.layers[layer].state != "completed"), None))
        return self._result(final)


__all__ = [
    "DeletionCoordinatorError", "DeletionCoordinatorResult",
    "FourLayerDeletionCoordinator", "FourLayerDeletionRequest",
]
