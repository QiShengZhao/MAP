"""Read-only Dataset deletion eligibility boundary (3H5).

Dataset retention is currently free-text metadata and the Dataset Registry has
no legal-hold or published-object-key authority.  This module therefore does
not delete ORM rows or object-store keys.  It verifies the narrow dataset
scope, frozen-version boundary, and an injected compliance receipt so a later
destructive authority can make an informed decision without treating this
eligibility check as deletion completion.
"""
from __future__ import annotations

import inspect
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Mapping, Protocol

from sqlalchemy import select

from agent.domain.dataset_models import Dataset, DatasetVersion


class DatasetDeletionEligibilityError(ValueError):
    """Stable, secret-free eligibility contract failure."""


class DatasetDeletionEligibilityAuthority(Protocol):
    def assess_deletion(self, request: "DatasetDeletionEligibilityRequest") -> Any: ...


_REQUEST_FIELDS = frozenset({"request_id", "tenant_id", "env", "dataset_id", "version_ids"})
_RECEIPT_FIELDS = _REQUEST_FIELDS | frozenset({
    "legal_hold", "retention_expired", "frozen_references_clear",
    "authority", "authority_version", "assessed_at",
})
_SENSITIVE = ("secret", "token", "password", "credential", "api_key",
              "access_key", "authorization")


def _id(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise DatasetDeletionEligibilityError("dataset deletion identity is incomplete")
    text = value.strip()
    if (len(text) > 128 or "://" in text or "@" in text or "\\" in text or
            any(ord(char) < 32 or ord(char) == 127 for char in text) or
            any(marker in text.lower() for marker in _SENSITIVE)):
        raise DatasetDeletionEligibilityError("dataset deletion identity is invalid")
    return text


def _versions(value: Any) -> tuple[str, ...]:
    if not isinstance(value, (tuple, list)) or not value:
        raise DatasetDeletionEligibilityError("dataset deletion versions are required")
    result = tuple(_id(item) for item in value)
    if len(set(result)) != len(result):
        raise DatasetDeletionEligibilityError("dataset deletion versions are invalid")
    return result


@dataclass(frozen=True)
class DatasetDeletionEligibilityRequest:
    request_id: str
    tenant_id: str
    env: str
    dataset_id: str
    version_ids: tuple[str, ...]

    def __post_init__(self) -> None:
        object.__setattr__(self, "request_id", _id(self.request_id))
        object.__setattr__(self, "tenant_id", _id(self.tenant_id))
        if self.env not in {"sim", "prod"}:
            raise DatasetDeletionEligibilityError("dataset deletion environment is invalid")
        object.__setattr__(self, "dataset_id", _id(self.dataset_id))
        object.__setattr__(self, "version_ids", _versions(self.version_ids))

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "DatasetDeletionEligibilityRequest":
        if not isinstance(value, Mapping) or frozenset(value) != _REQUEST_FIELDS:
            raise DatasetDeletionEligibilityError("dataset deletion request is invalid")
        try:
            return cls(**dict(value))
        except (TypeError, ValueError) as exc:
            raise DatasetDeletionEligibilityError("dataset deletion request is invalid") from exc

    def as_dict(self) -> dict[str, Any]:
        return {**asdict(self), "version_ids": list(self.version_ids)}


@dataclass(frozen=True)
class DatasetDeletionEligibilityReceipt:
    request_id: str
    tenant_id: str
    env: str
    dataset_id: str
    version_ids: tuple[str, ...]
    legal_hold: bool
    retention_expired: bool
    frozen_references_clear: bool
    authority: str
    authority_version: str
    assessed_at: str

    def as_dict(self) -> dict[str, Any]:
        return {**asdict(self), "version_ids": list(self.version_ids)}


def _receipt(value: Any) -> DatasetDeletionEligibilityReceipt:
    if isinstance(value, Mapping):
        if frozenset(value) != _RECEIPT_FIELDS:
            raise DatasetDeletionEligibilityError("dataset deletion receipt is invalid")
        try:
            prepared = dict(value)
            prepared["version_ids"] = _versions(prepared["version_ids"])
            receipt = DatasetDeletionEligibilityReceipt(**prepared)
        except (KeyError, TypeError, ValueError) as exc:
            raise DatasetDeletionEligibilityError("dataset deletion receipt is invalid") from exc
    elif isinstance(value, DatasetDeletionEligibilityReceipt):
        receipt = value
    else:
        raise DatasetDeletionEligibilityError("dataset deletion receipt is invalid")
    # Apply the same bounded, secret-free validation to direct dataclass input.
    DatasetDeletionEligibilityRequest(
        request_id=receipt.request_id, tenant_id=receipt.tenant_id, env=receipt.env,
        dataset_id=receipt.dataset_id, version_ids=receipt.version_ids)
    _id(receipt.authority)
    _id(receipt.authority_version)
    if (receipt.legal_hold is not False or receipt.retention_expired is not True or
            receipt.frozen_references_clear is not True):
        raise DatasetDeletionEligibilityError("dataset deletion receipt is ineligible")
    try:
        assessed_at = datetime.fromisoformat(receipt.assessed_at.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError) as exc:
        raise DatasetDeletionEligibilityError("dataset deletion receipt is invalid") from exc
    if assessed_at.tzinfo is None or assessed_at.utcoffset() is None:
        raise DatasetDeletionEligibilityError("dataset deletion receipt is invalid")
    return receipt


async def _call(authority: Any, request: DatasetDeletionEligibilityRequest) -> Any:
    fn = getattr(authority, "assess_deletion", authority)
    if not callable(fn):
        raise DatasetDeletionEligibilityError("dataset deletion authority is unavailable")
    try:
        parameters = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        parameters = {}
    keyword_only = ("request" in parameters and
                    parameters["request"].kind.name == "KEYWORD_ONLY")
    value = fn(request=request) if keyword_only else fn(request)
    return await value if inspect.isawaitable(value) else value


@dataclass(frozen=True)
class DatasetDeletionEligibilityReport:
    """A read-only result; ``eligible`` never means metadata/object deletion."""

    request: DatasetDeletionEligibilityRequest
    eligible: bool = field(init=False, default=False)
    reason: str = field(init=False, default="dataset_deletion_authority_missing")
    receipt: DatasetDeletionEligibilityReceipt | None = field(init=False, default=None)
    metadata_deleted: bool = field(init=False, default=False)
    objects_deleted: bool = field(init=False, default=False)

    @classmethod
    def _failure(cls, request: DatasetDeletionEligibilityRequest,
                 reason: str) -> "DatasetDeletionEligibilityReport":
        report = cls(request)
        object.__setattr__(report, "reason", reason)
        return report

    @classmethod
    def _eligible(cls, request: DatasetDeletionEligibilityRequest,
                  receipt: DatasetDeletionEligibilityReceipt) -> "DatasetDeletionEligibilityReport":
        report = cls(request)
        object.__setattr__(report, "eligible", True)
        object.__setattr__(report, "reason", "dataset_deletion_eligible_not_executed")
        object.__setattr__(report, "receipt", receipt)
        return report

    def as_dict(self) -> dict[str, Any]:
        return {
            **self.request.as_dict(), "eligible": self.eligible, "reason": self.reason,
            "metadata_deleted": self.metadata_deleted, "objects_deleted": self.objects_deleted,
            "receipt": self.receipt.as_dict() if self.receipt is not None else None,
        }


class DatasetDeletionEligibilityService:
    """Read Dataset Registry scope then ask the injected compliance authority."""

    def __init__(self, session: Any,
                 authority: DatasetDeletionEligibilityAuthority | Any | None) -> None:
        self.session = session
        self.authority = authority

    async def assess(self, request: DatasetDeletionEligibilityRequest | Mapping[str, Any]
                     ) -> DatasetDeletionEligibilityReport:
        candidate = (DatasetDeletionEligibilityRequest.from_mapping(request)
                     if isinstance(request, Mapping) else request)
        if not isinstance(candidate, DatasetDeletionEligibilityRequest):
            raise DatasetDeletionEligibilityError("dataset deletion request is invalid")
        dataset = await self.session.scalar(select(Dataset).where(
            Dataset.id == candidate.dataset_id, Dataset.tenant_id == candidate.tenant_id))
        if dataset is None:
            raise DatasetDeletionEligibilityError("dataset deletion scope is invalid")
        rows = list((await self.session.scalars(select(DatasetVersion).where(
            DatasetVersion.id.in_(candidate.version_ids),
            DatasetVersion.dataset_id == candidate.dataset_id,
            DatasetVersion.tenant_id == candidate.tenant_id,
            DatasetVersion.env == candidate.env))).all())
        if {row.id for row in rows} != set(candidate.version_ids):
            raise DatasetDeletionEligibilityError("dataset deletion scope is invalid")
        if any(row.status != "frozen" or row.is_frozen is not True for row in rows):
            return DatasetDeletionEligibilityReport._failure(
                candidate, "dataset_versions_not_frozen")
        if self.authority is None:
            return DatasetDeletionEligibilityReport._failure(
                candidate, "dataset_deletion_authority_missing")
        try:
            receipt = _receipt(await _call(self.authority, candidate))
            if (receipt.request_id != candidate.request_id or
                    receipt.tenant_id != candidate.tenant_id or receipt.env != candidate.env or
                    receipt.dataset_id != candidate.dataset_id or
                    receipt.version_ids != candidate.version_ids):
                raise DatasetDeletionEligibilityError("dataset deletion receipt scope mismatch")
        except DatasetDeletionEligibilityError:
            return DatasetDeletionEligibilityReport._failure(
                candidate, "dataset_deletion_receipt_invalid")
        except Exception:
            return DatasetDeletionEligibilityReport._failure(
                candidate, "dataset_deletion_authority_unavailable")
        return DatasetDeletionEligibilityReport._eligible(candidate, receipt)


__all__ = [
    "DatasetDeletionEligibilityAuthority", "DatasetDeletionEligibilityError",
    "DatasetDeletionEligibilityReceipt", "DatasetDeletionEligibilityReport",
    "DatasetDeletionEligibilityRequest", "DatasetDeletionEligibilityService",
]
