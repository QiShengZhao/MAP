"""HTTP access to the governed Dataset Registry metadata (3E/3J seam).

This router is deliberately only an adapter.  ``DatasetMetadataService`` is
still the sole registry/read/redaction authority and
``DatasetMetadataAccessService`` is still the sole authorization + audit
gate.  The three authority dependencies below are intentionally unavailable
by default: deployment wiring must provide the existing 3J authorization,
approval and audit implementations.  No process-local allowlist, audit log,
object-store client, or payload fallback is permitted here.
"""
from __future__ import annotations

import inspect
from collections.abc import Mapping
from typing import Any, Literal

from fastapi import APIRouter, Body, Depends, HTTPException
from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from thor.intelligence.dataset.metadata import (
    DatasetMetadataAuthorizationError,
    DatasetMetadataDiff,
    DatasetMetadataError,
    DatasetMetadataExport,
    DatasetMetadataExportError,
    DatasetMetadataScopeError,
    DatasetMetadataService,
    DatasetMetadataView,
    ExportAuthorizer,
)
from thor.intelligence.dataset.metadata_access import (
    DatasetMetadataAccessAuthorizationReceipt,
    DatasetMetadataAccessError,
    DatasetMetadataAccessRequest,
    DatasetMetadataAccessService,
    MetadataAccessAuditSink,
    MetadataAccessAuthorizer,
)
from thor.api.deps import AuthContext, get_auth
from thor_platform.db import get_db_for
from thor_platform.db_bindings import PLATFORM


router = APIRouter(tags=["dataset-metadata"])
get_db_metadata = get_db_for(PLATFORM)


class _StrictRequest(BaseModel):
    """Pydantic wire DTO shared by all metadata operations.

    ``hide_input_in_errors`` matters here: an unknown field can contain an
    accidentally pasted token or sample payload, and FastAPI otherwise
    serializes that rejected input in its 422 response.
    """

    model_config = ConfigDict(
        extra="forbid",
        str_strip_whitespace=True,
        hide_input_in_errors=True,
    )
    tenant_id: str = Field(min_length=1, max_length=128)
    env: Literal["sim", "prod"]
    request_id: str = Field(min_length=1, max_length=160)


class DatasetMetadataReadIn(_StrictRequest):
    dataset_id: str = Field(min_length=1, max_length=128)
    version: int = Field(ge=1)
    operation: Literal["read"] = "read"


class DatasetMetadataDiffIn(_StrictRequest):
    dataset_id: str = Field(min_length=1, max_length=128)
    from_version: int = Field(ge=1)
    to_version: int = Field(ge=1)
    operation: Literal["diff"] = "diff"

    @model_validator(mode="after")
    def _different_versions(self) -> "DatasetMetadataDiffIn":
        if self.from_version == self.to_version:
            raise ValueError("diff requires two different versions")
        return self


class DatasetMetadataExportIn(_StrictRequest):
    dataset_id: str = Field(min_length=1, max_length=128)
    version: int = Field(ge=1)
    operation: Literal["export"] = "export"
    # Keep the field optional at parsing time so the route can return the
    # explicit authorization denial (403) for a missing approval, rather than
    # treating a policy decision as a body-shape failure.  ``_execute`` still
    # refuses every export without a non-empty reference.
    approval_ref: str | None = Field(default=None, min_length=1, max_length=256)


def get_metadata_access_authorizer() -> MetadataAccessAuthorizer | None:
    """Return the deployed 3J metadata authorization authority.

    There is deliberately no local default.  Tests and deployment assembly
    override this dependency with the real scoped authority.
    """

    return None


def get_metadata_access_audit_sink() -> MetadataAccessAuditSink | None:
    """Return the deployed durable 3J audit authority, never an in-memory log."""

    return None


def get_metadata_export_authorizer() -> ExportAuthorizer | None:
    """Return the existing Dataset Registry export authority."""

    return None


def get_dataset_metadata_service(
    db=Depends(get_db_metadata),
    export_authorizer: ExportAuthorizer | None = Depends(
        get_metadata_export_authorizer),
) -> DatasetMetadataService | None:
    """Construct the existing metadata registry service for this request."""

    if db is None:
        # A missing registry is a service-unavailable condition, not an empty
        # registry.  In particular, never turn a failed DB dependency into a
        # successful response containing a fabricated empty manifest.
        return None
    return DatasetMetadataService(db, export_authorizer=export_authorizer)


def get_dataset_metadata_access_service(
    metadata_service: DatasetMetadataService | None = Depends(
        get_dataset_metadata_service),
    authorizer: MetadataAccessAuthorizer | None = Depends(
        get_metadata_access_authorizer),
    audit_sink: MetadataAccessAuditSink | None = Depends(
        get_metadata_access_audit_sink),
) -> DatasetMetadataAccessService | None:
    """Build the application gate from injected authorities only."""

    if metadata_service is None:
        return None
    return DatasetMetadataAccessService(
        metadata_service, authorizer=authorizer, audit_sink=audit_sink)


# Short aliases are kept as override-friendly seams for service assembly.  The
# dependency objects remain identical, so overriding either spelling affects
# the same FastAPI dependency graph.
get_metadata_authorizer = get_metadata_access_authorizer
get_metadata_audit_sink = get_metadata_access_audit_sink
get_metadata_service = get_dataset_metadata_service
get_metadata_access_service = get_dataset_metadata_access_service


def _parse_body(raw: Any, model: type[_StrictRequest]) -> _StrictRequest:
    """Validate a body without letting FastAPI echo rejected input."""

    try:
        if not isinstance(raw, Mapping):
            raise ValueError("request body must be an object")
        return model.model_validate(raw)
    except (ValidationError, TypeError, ValueError):
        raise HTTPException(422, "dataset metadata request is invalid") from None


def _identity(value: Any, _field_name: str) -> str:
    """Bounded request identity validation with a stable public error."""

    if not isinstance(value, str) or not value.strip() or len(value) > 160:
        raise HTTPException(422, "dataset metadata request is invalid")
    value = value.strip()
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise HTTPException(422, "dataset metadata request is invalid")
    if any(marker in value.lower() for marker in (
            "secret", "token", "password", "credential", "authorization")):
        raise HTTPException(422, "dataset metadata request is invalid")
    if "@" in value or "\\" in value or "://" in value:
        raise HTTPException(422, "dataset metadata request is invalid")
    return value


def _scope(auth: AuthContext, tenant_id: str, env: str) -> None:
    """Bind every request to the authenticated tenant and actor scope."""

    # Metadata application access does not expose a platform-admin cross-
    # tenant escape hatch: the explicit tenant in body/query must equal the
    # authenticated tenant.  This is stricter than registry administration
    # and prevents a metadata read from becoming a tenant enumeration oracle.
    if tenant_id != auth.tenant_id:
        raise HTTPException(403, "cross-tenant metadata access denied")
    claimed_env = getattr(auth, "env", None)
    if claimed_env is not None and claimed_env != env:
        raise HTTPException(403, "cross-environment metadata access denied")
    if getattr(auth, "actor_kind", "user") == "agent" and env != "sim":
        raise HTTPException(403, "agent metadata access is limited to sim")
    _identity(auth.user_id, "actor_id")


def _request(
    auth: AuthContext,
    *,
    request_id: str,
    tenant_id: str,
    env: str,
    dataset_id: str,
    operation: Literal["read", "diff", "export"],
    version: int | None = None,
    from_version: int | None = None,
    to_version: int | None = None,
    approval_ref: str | None = None,
) -> DatasetMetadataAccessRequest:
    _scope(auth, tenant_id, env)
    request_id = _identity(request_id, "request_id")
    dataset_id = _identity(dataset_id, "dataset_id")
    if approval_ref is not None:
        approval_ref = _identity(approval_ref, "approval_ref")
    return DatasetMetadataAccessRequest(
        request_id=request_id,
        tenant_id=tenant_id,
        env=env,
        actor_id=auth.user_id,
        dataset_id=dataset_id,
        operation=operation,
        version=version,
        from_version=from_version,
        to_version=to_version,
        approval_ref=approval_ref,
    )


def _authority_error(access: DatasetMetadataAccessService | None) -> None:
    if access is None:
        raise HTTPException(503, "dataset metadata registry is unavailable")
    if type(access) is not DatasetMetadataAccessService:
        raise HTTPException(503, "dataset metadata registry is unavailable")
    if access.authorizer is None or not callable(access.authorizer):
        raise HTTPException(501, "dataset metadata authorization authority is unavailable")
    if access.audit_sink is None or not callable(access.audit_sink):
        raise HTTPException(501, "dataset metadata audit authority is unavailable")


def _contains_unsafe_output(value: Any, *, key: str = "") -> bool:
    """Reject an authority result that is not the existing safe metadata view."""

    normalized = key.lower().replace("-", "_")
    if normalized in {
        "payload", "prompt", "generation_prompt", "metadata_json",
        "object_bytes", "sample_payload", "raw_sample",
    }:
        return True
    if normalized == "secret_ref" and value != "[REDACTED]":
        return True
    if isinstance(value, Mapping):
        for nested_key, nested in value.items():
            nested_name = str(nested_key)
            compact = nested_name.lower().replace("-", "_")
            if any(marker in compact for marker in (
                    "secret", "token", "password", "credential", "authorization")):
                if nested != "[REDACTED]":
                    return True
            if _contains_unsafe_output(nested, key=nested_name):
                return True
    elif isinstance(value, (list, tuple, set)):
        return any(_contains_unsafe_output(item) for item in value)
    elif isinstance(value, (bytes, bytearray, memoryview)):
        return True
    return False


def _public_result(
    result: Any,
    request: DatasetMetadataAccessRequest,
) -> dict[str, Any]:
    expected: dict[str, type[Any]] = {
        "read": DatasetMetadataView,
        "diff": DatasetMetadataDiff,
        "export": DatasetMetadataExport,
    }
    if type(result) is not expected[request.operation]:
        raise HTTPException(503, "dataset metadata result is unavailable")
    if (result.tenant_id != request.tenant_id
            or result.env != request.env
            or result.dataset_id != request.dataset_id):
        raise HTTPException(503, "dataset metadata result is unavailable")
    try:
        rendered = result.as_dict()
    except Exception:
        raise HTTPException(503, "dataset metadata result is unavailable") from None
    if not isinstance(rendered, dict) or _contains_unsafe_output(rendered):
        raise HTTPException(503, "dataset metadata result is unavailable")
    return rendered


async def _export_approval_bound(
    access: DatasetMetadataAccessService,
    approval_ref: str,
) -> DatasetMetadataAccessService:
    """Bind caller approval_ref to the authority-owned authorization receipt."""

    original = access.authorizer
    if original is None or not callable(original):
        return access

    async def authorize(request: DatasetMetadataAccessRequest) -> Any:
        receipt = original(request)
        if inspect.isawaitable(receipt):
            receipt = await receipt
        if (type(receipt) is not DatasetMetadataAccessAuthorizationReceipt
                or receipt.approval_ref != approval_ref):
            raise DatasetMetadataAccessError(
                "metadata export authorization denied")
        return receipt

    return DatasetMetadataAccessService(
        access.metadata_service, authorizer=authorize,
        audit_sink=access.audit_sink)


async def _execute(
    access: DatasetMetadataAccessService | None,
    request: DatasetMetadataAccessRequest,
) -> dict[str, Any]:
    """Execute only after all authority seams and scope are present."""

    _authority_error(access)
    assert access is not None  # narrowed by _authority_error for type checkers
    if request.operation == "export":
        if not request.approval_ref:
            raise HTTPException(403, "metadata export approval is required")
        access = await _export_approval_bound(access, request.approval_ref)
    try:
        if request.operation == "read":
            result = await access.read(request)
        elif request.operation == "diff":
            result = await access.diff(request)
        else:
            result = await access.export(request)
    except HTTPException:
        raise
    except DatasetMetadataAccessError as exc:
        detail = str(exc)
        if "scope not found" in detail:
            raise HTTPException(404, "dataset metadata not found") from None
        if detail in {
            "metadata access authorization is invalid",
            "metadata export authorization is invalid",
            "metadata export authorization denied",
        }:
            raise HTTPException(403, "dataset metadata access denied") from None
        # Authority transport failures, registry failures, and audit failures
        # are availability incidents rather than permission denials.
        # Data is never returned when the audit acknowledgement is absent.
        raise HTTPException(503, "dataset metadata access is unavailable") from None
    except (DatasetMetadataScopeError,):
        raise HTTPException(404, "dataset metadata not found") from None
    except DatasetMetadataExportError:
        raise HTTPException(409, "dataset metadata export is unavailable") from None
    except DatasetMetadataAuthorizationError:
        raise HTTPException(403, "dataset metadata export is not authorized") from None
    except DatasetMetadataError:
        raise HTTPException(422, "dataset metadata request is invalid") from None
    except Exception:
        # Registry/driver/provider details must not cross this boundary.
        raise HTTPException(503, "dataset metadata registry is unavailable") from None
    return _public_result(result, request)


async def _read_body(
    raw: Any,
    auth: AuthContext,
    access: DatasetMetadataAccessService | None,
) -> dict[str, Any]:
    body = _parse_body(raw, DatasetMetadataReadIn)
    assert isinstance(body, DatasetMetadataReadIn)
    request = _request(
        auth, request_id=body.request_id, tenant_id=body.tenant_id,
        env=body.env, dataset_id=body.dataset_id, operation="read",
        version=body.version)
    return await _execute(access, request)


async def _diff_body(
    raw: Any,
    auth: AuthContext,
    access: DatasetMetadataAccessService | None,
) -> dict[str, Any]:
    body = _parse_body(raw, DatasetMetadataDiffIn)
    assert isinstance(body, DatasetMetadataDiffIn)
    request = _request(
        auth, request_id=body.request_id, tenant_id=body.tenant_id,
        env=body.env, dataset_id=body.dataset_id, operation="diff",
        from_version=body.from_version, to_version=body.to_version)
    return await _execute(access, request)


async def _export_body(
    raw: Any,
    auth: AuthContext,
    access: DatasetMetadataAccessService | None,
) -> dict[str, Any]:
    body = _parse_body(raw, DatasetMetadataExportIn)
    assert isinstance(body, DatasetMetadataExportIn)
    request = _request(
        auth, request_id=body.request_id, tenant_id=body.tenant_id,
        env=body.env, dataset_id=body.dataset_id, operation="export",
        version=body.version, approval_ref=body.approval_ref)
    return await _execute(access, request)


@router.post("/v1/dataset-metadata/read")
async def read_dataset_metadata(
    raw: Any = Body(...),
    auth: AuthContext = Depends(get_auth),
    access: DatasetMetadataAccessService | None = Depends(
        get_dataset_metadata_access_service),
) -> dict[str, Any]:
    return await _read_body(raw, auth, access)


@router.post("/v1/dataset-metadata/diff")
async def diff_dataset_metadata(
    raw: Any = Body(...),
    auth: AuthContext = Depends(get_auth),
    access: DatasetMetadataAccessService | None = Depends(
        get_dataset_metadata_access_service),
) -> dict[str, Any]:
    return await _diff_body(raw, auth, access)


@router.post("/v1/dataset-metadata/export")
async def export_dataset_metadata(
    raw: Any = Body(...),
    auth: AuthContext = Depends(get_auth),
    access: DatasetMetadataAccessService | None = Depends(
        get_dataset_metadata_access_service),
) -> dict[str, Any]:
    return await _export_body(raw, auth, access)


__all__ = [
    "DatasetMetadataDiffIn", "DatasetMetadataExportIn", "DatasetMetadataReadIn",
    "DatasetMetadataAccessService", "get_dataset_metadata_access_service",
    "get_dataset_metadata_service", "get_metadata_access_audit_sink",
    "get_metadata_access_authorizer", "get_metadata_audit_sink",
    "get_metadata_authorizer", "get_metadata_export_authorizer",
    "get_metadata_service", "router",
]
