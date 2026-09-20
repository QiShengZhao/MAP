"""Fail-closed model-artifact checksum declaration boundary (3H2-1).

This is intentionally a *metadata* validator.  It binds an artifact
declaration to the tenant, environment, model version and training run that
will own it, but never opens an object-store URI.  A syntactically valid
checksum is not evidence that object bytes were read or that a remote store
verified them; that requires a separately deployed storage authority.
"""
from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field as dataclass_field
from typing import Any, Mapping
from urllib.parse import urlsplit


class ArtifactChecksumError(ValueError):
    """Stable, secret-free artifact supply-chain contract failure."""


_FIELDS = frozenset({
    "tenant_id", "env", "model_version_id", "training_run_id",
    "artifact_uri", "sha256",
})
_SHA256 = re.compile(r"[0-9a-f]{64}\Z")
_SECRET_MARKERS = ("secret", "token", "password", "credential", "api_key",
                   "access_key", "authorization")
_MAX_IDENTITY_LENGTH = 256


def _text(value: Any) -> str:
    if not isinstance(value, str) or not value.strip():
        raise ArtifactChecksumError("artifact checksum identity is incomplete")
    return value.strip()


def _identity(value: Any) -> str:
    """Bounded public identifier; never allow a credential or URL-shaped ID."""
    identity = _text(value)
    lowered = identity.lower()
    if (len(identity) > _MAX_IDENTITY_LENGTH or "://" in identity or "@" in identity or
            "\\" in identity or any(ord(char) < 32 or ord(char) == 127 for char in identity) or
            any(marker in lowered for marker in _SECRET_MARKERS)):
        raise ArtifactChecksumError("artifact checksum identity is invalid")
    return identity


def _uri(value: Any) -> str:
    uri = _text(value)
    try:
        parsed = urlsplit(uri)
    except ValueError as exc:
        raise ArtifactChecksumError("artifact URI is invalid") from exc
    # Models belong in a bounded artifact store namespace.  Presigned/network
    # URLs, query strings and user-info can carry credentials and are not an
    # immutable artifact identity.
    if (parsed.scheme not in {"s3", "minio"} or not parsed.netloc or
            not parsed.path or parsed.path == "/" or "\\" in uri or
            any(ord(char) < 32 or ord(char) == 127 for char in uri) or
            parsed.username is not None or
            parsed.password is not None or parsed.query or parsed.fragment or
            any(marker in uri.lower() for marker in _SECRET_MARKERS)):
        raise ArtifactChecksumError("artifact URI is invalid")
    return uri


@dataclass(frozen=True)
class ArtifactChecksumDeclaration:
    """Scope-bound SHA-256 declaration supplied to a storage authority."""

    tenant_id: str
    env: str
    model_version_id: str
    training_run_id: str
    artifact_uri: str
    sha256: str

    def __post_init__(self) -> None:
        object.__setattr__(self, "tenant_id", _identity(self.tenant_id))
        if self.env not in {"sim", "prod"}:
            raise ArtifactChecksumError("artifact environment is invalid")
        object.__setattr__(self, "model_version_id", _identity(self.model_version_id))
        object.__setattr__(self, "training_run_id", _identity(self.training_run_id))
        object.__setattr__(self, "artifact_uri", _uri(self.artifact_uri))
        digest = _text(self.sha256)
        if not _SHA256.fullmatch(digest):
            raise ArtifactChecksumError("artifact checksum must be lowercase SHA-256")
        object.__setattr__(self, "sha256", digest)

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any]) -> "ArtifactChecksumDeclaration":
        if not isinstance(value, Mapping) or frozenset(value) != _FIELDS:
            raise ArtifactChecksumError("artifact checksum declaration is invalid")
        try:
            return cls(**dict(value))
        except (TypeError, ValueError) as exc:
            raise ArtifactChecksumError("artifact checksum declaration is invalid") from exc

    def as_dict(self) -> dict[str, str]:
        return asdict(self)


@dataclass(frozen=True)
class ArtifactChecksumReport:
    """Accepted declaration, explicitly not an object-store verification."""

    declaration: ArtifactChecksumDeclaration
    declared: bool = dataclass_field(init=False, default=True)
    object_store_verified: bool = dataclass_field(init=False, default=False)
    reason: str = dataclass_field(init=False,
                                  default="checksum_declared_not_object_store_verified")

    def as_dict(self) -> dict[str, Any]:
        return {
            **self.declaration.as_dict(), "declared": self.declared,
            "object_store_verified": self.object_store_verified,
            "reason": self.reason,
        }


class ArtifactChecksumValidator:
    """Compare one declaration with the already-selected authority scope."""

    def __init__(self, *, tenant_id: str, env: str, model_version_id: str,
                 training_run_id: str) -> None:
        self.tenant_id = _identity(tenant_id)
        if env not in {"sim", "prod"}:
            raise ArtifactChecksumError("artifact environment is invalid")
        self.env = env
        self.model_version_id = _identity(model_version_id)
        self.training_run_id = _identity(training_run_id)

    def validate(self, declaration: ArtifactChecksumDeclaration | Mapping[str, Any]
                 ) -> ArtifactChecksumReport:
        candidate = (ArtifactChecksumDeclaration.from_mapping(declaration)
                     if isinstance(declaration, Mapping) else declaration)
        if not isinstance(candidate, ArtifactChecksumDeclaration):
            raise ArtifactChecksumError("artifact checksum declaration is invalid")
        if (candidate.tenant_id != self.tenant_id or candidate.env != self.env or
                candidate.model_version_id != self.model_version_id or
                candidate.training_run_id != self.training_run_id):
            raise ArtifactChecksumError("artifact checksum scope mismatch")
        return ArtifactChecksumReport(declaration=candidate)


__all__ = [
    "ArtifactChecksumDeclaration", "ArtifactChecksumError", "ArtifactChecksumReport",
    "ArtifactChecksumValidator",
]
