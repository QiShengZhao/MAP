"""Injected object-store verification authority boundary (3H2-1).

The authority, not this module, owns object-store credentials and byte reads.
This seam only validates its strict, scope-bound receipt.  A declaration is
never treated as verified when the authority is absent, unavailable, malformed
or reports anything other than the singleton boolean ``True``.
"""
from __future__ import annotations

import inspect
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Mapping, Protocol

from .artifact_checksum import ArtifactChecksumDeclaration


class ArtifactVerificationError(ValueError):
    """Stable, secret-free verification authority contract failure."""


class ArtifactVerificationAuthority(Protocol):
    def verify_artifact(self, declaration: ArtifactChecksumDeclaration) -> Any: ...


_RECEIPT_FIELDS = frozenset({
    "tenant_id", "env", "model_version_id", "training_run_id", "artifact_uri",
    "sha256", "verified", "verified_at", "authority", "authority_version",
})
_SECRET_MARKERS = ("secret", "token", "password", "credential", "api_key",
                   "access_key", "authorization")


def _safe_authority_id(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ArtifactVerificationError("artifact verification authority is invalid")
    text = value.strip()
    if (len(text) > 128 or "://" in text or "@" in text or "\\" in text or
            any(ord(char) < 32 or ord(char) == 127 for char in text) or
            any(marker in text.lower() for marker in _SECRET_MARKERS)):
        raise ArtifactVerificationError("artifact verification authority is invalid")
    return text


@dataclass(frozen=True)
class ArtifactVerificationReceipt:
    tenant_id: str
    env: str
    model_version_id: str
    training_run_id: str
    artifact_uri: str
    sha256: str
    verified: bool
    verified_at: str
    authority: str
    authority_version: str

    def as_dict(self) -> dict[str, Any]:
        return asdict(self)


def _receipt(value: Any) -> ArtifactVerificationReceipt:
    if isinstance(value, Mapping):
        if frozenset(value) != _RECEIPT_FIELDS:
            raise ArtifactVerificationError("artifact verification receipt is invalid")
        try:
            receipt = ArtifactVerificationReceipt(**dict(value))
        except (TypeError, ValueError) as exc:
            raise ArtifactVerificationError("artifact verification receipt is invalid") from exc
    elif isinstance(value, ArtifactVerificationReceipt):
        receipt = value
    else:
        raise ArtifactVerificationError("artifact verification receipt is invalid")
    if receipt.verified is not True:
        raise ArtifactVerificationError("artifact verification receipt is invalid")
    _safe_authority_id(receipt.authority)
    _safe_authority_id(receipt.authority_version)
    try:
        verified_at = datetime.fromisoformat(receipt.verified_at.replace("Z", "+00:00"))
    except (AttributeError, TypeError, ValueError) as exc:
        raise ArtifactVerificationError("artifact verification receipt is invalid") from exc
    if verified_at.tzinfo is None or verified_at.utcoffset() is None:
        raise ArtifactVerificationError("artifact verification receipt is invalid")
    return receipt


def _validate(receipt: ArtifactVerificationReceipt,
              declaration: ArtifactChecksumDeclaration) -> None:
    for name in ("tenant_id", "env", "model_version_id", "training_run_id",
                 "artifact_uri", "sha256"):
        if getattr(receipt, name) != getattr(declaration, name):
            raise ArtifactVerificationError("artifact verification receipt scope mismatch")


async def _call(authority: Any, declaration: ArtifactChecksumDeclaration) -> Any:
    fn = getattr(authority, "verify_artifact", authority)
    if not callable(fn):
        raise ArtifactVerificationError("artifact verification authority is unavailable")
    try:
        parameters = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        parameters = {}
    keyword_only = ("declaration" in parameters and
                    parameters["declaration"].kind.name == "KEYWORD_ONLY")
    value = fn(declaration=declaration) if keyword_only else fn(declaration)
    return await value if inspect.isawaitable(value) else value


@dataclass(frozen=True)
class ArtifactVerificationReport:
    """Public outcome with construction-fixed verification conclusions."""

    declaration: ArtifactChecksumDeclaration
    verified: bool = field(init=False, default=False)
    object_store_verified: bool = field(init=False, default=False)
    reason: str = field(init=False, default="artifact_verification_authority_missing")
    receipt: ArtifactVerificationReceipt | None = field(init=False, default=None)

    @classmethod
    def _failure(cls, declaration: ArtifactChecksumDeclaration,
                 reason: str) -> "ArtifactVerificationReport":
        report = cls(declaration)
        object.__setattr__(report, "reason", reason)
        return report

    @classmethod
    def _verified(cls, declaration: ArtifactChecksumDeclaration,
                  receipt: ArtifactVerificationReceipt) -> "ArtifactVerificationReport":
        report = cls(declaration)
        object.__setattr__(report, "verified", True)
        object.__setattr__(report, "object_store_verified", True)
        object.__setattr__(report, "reason", "artifact_object_store_verified")
        object.__setattr__(report, "receipt", receipt)
        return report

    def as_dict(self) -> dict[str, Any]:
        return {
            **self.declaration.as_dict(), "verified": self.verified,
            "object_store_verified": self.object_store_verified,
            "reason": self.reason,
            "receipt": self.receipt.as_dict() if self.receipt is not None else None,
        }


class ArtifactObjectStoreVerificationService:
    """Verify a declaration only through an injected byte-reading authority."""

    def __init__(self, authority: ArtifactVerificationAuthority | Any | None) -> None:
        self.authority = authority

    async def verify(self, declaration: ArtifactChecksumDeclaration | Mapping[str, Any]
                     ) -> ArtifactVerificationReport:
        try:
            candidate = (ArtifactChecksumDeclaration.from_mapping(declaration)
                         if isinstance(declaration, Mapping) else declaration)
            if not isinstance(candidate, ArtifactChecksumDeclaration):
                raise ArtifactVerificationError("artifact declaration is invalid")
        except Exception:
            # Do not expose declaration content that may have arrived from an
            # untrusted orchestration boundary.
            return ArtifactVerificationReport._failure(
                declaration if isinstance(declaration, ArtifactChecksumDeclaration)
                else _placeholder_declaration(), "artifact_declaration_invalid")
        if self.authority is None:
            return ArtifactVerificationReport._failure(
                candidate, "artifact_verification_authority_missing")
        try:
            receipt = _receipt(await _call(self.authority, candidate))
            _validate(receipt, candidate)
        except ArtifactVerificationError:
            return ArtifactVerificationReport._failure(
                candidate, "artifact_verification_receipt_invalid")
        except Exception:
            return ArtifactVerificationReport._failure(
                candidate, "artifact_verification_authority_unavailable")
        return ArtifactVerificationReport._verified(candidate, receipt)


def _placeholder_declaration() -> ArtifactChecksumDeclaration:
    """Internal redacted identity for an invalid externally supplied mapping."""
    return ArtifactChecksumDeclaration(
        tenant_id="invalid", env="sim", model_version_id="invalid",
        training_run_id="invalid", artifact_uri="s3://invalid/invalid",
        sha256="0" * 64)


__all__ = [
    "ArtifactObjectStoreVerificationService", "ArtifactVerificationAuthority",
    "ArtifactVerificationError", "ArtifactVerificationReceipt", "ArtifactVerificationReport",
]
