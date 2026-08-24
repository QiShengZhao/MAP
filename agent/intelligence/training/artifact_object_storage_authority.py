"""Explicit ObjectStorage byte authority for 3H2 artifact declarations.

This module intentionally has no module-level storage client or credentials.
Callers must explicitly inject the existing ``ObjectStorage``-shaped object and
one fixed model-artifact bucket.  It performs one exact-object ``get`` only;
there is no prefix/list fallback and no ambient default bucket.
"""
from __future__ import annotations

import hashlib
import hmac
import inspect
import re
from datetime import datetime, timezone
from typing import Any, Protocol
from urllib.parse import urlsplit

from .artifact_checksum import ArtifactChecksumDeclaration
from .artifact_verification import (ArtifactVerificationError,
                                    ArtifactVerificationReceipt)


class ArtifactObjectStorage(Protocol):
    """Narrow subset of ``app.infra.object_storage.ObjectStorage`` used here."""

    def get(self, key: str, bucket: str | None = None) -> Any: ...


_BUCKET = re.compile(r"[a-z0-9][a-z0-9.-]{1,61}[a-z0-9]\Z")
_COMPONENT = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z")
_AUTHORITY = "object-storage-sha256"
_AUTHORITY_VERSION = "v1"
_DEFAULT_MAX_OBJECT_BYTES = 512 * 1024 * 1024


class ArtifactObjectStorageAuthorityUnavailable(RuntimeError):
    """Internal retryable failure with a deliberately redacted public message.

    This is *not* an ``ArtifactVerificationError``: the generic authority
    boundary maps that family to a malformed receipt, while storage/clock
    outages must retain its existing ``authority_unavailable`` outcome.
    """


def _bucket(value: Any) -> str:
    if not isinstance(value, str) or not _BUCKET.fullmatch(value):
        raise ArtifactVerificationError("artifact object authority is invalid")
    return value


def _component(value: str) -> str:
    # Declaration identities are deliberately broader for metadata
    # compatibility.  Object-key components are not: a slash would change the
    # canonical scope, and ``.``/``..`` are never valid scoped authorities.
    if not _COMPONENT.fullmatch(value) or value in {".", ".."}:
        raise ArtifactVerificationError("artifact object is invalid")
    return value


def canonical_artifact_key(declaration: ArtifactChecksumDeclaration) -> str:
    """Map one declaration scope to the sole object key it may read."""
    if type(declaration) is not ArtifactChecksumDeclaration:
        raise ArtifactVerificationError("artifact object is invalid")
    tenant_id = _component(declaration.tenant_id)
    env = _component(declaration.env)
    model_version_id = _component(declaration.model_version_id)
    training_run_id = _component(declaration.training_run_id)
    return (f"models/{tenant_id}/env/{env}/versions/{model_version_id}/"
            f"runs/{training_run_id}/artifact.bin")


def _uri_key(declaration: ArtifactChecksumDeclaration, bucket: str) -> str:
    try:
        parsed = urlsplit(declaration.artifact_uri)
    except (TypeError, ValueError):
        raise ArtifactVerificationError("artifact object is invalid") from None
    if parsed.scheme not in {"s3", "minio"} or parsed.netloc != bucket:
        raise ArtifactVerificationError("artifact object is invalid")
    key = parsed.path.lstrip("/")
    if not key or parsed.path != f"/{key}" or parsed.query or parsed.fragment:
        raise ArtifactVerificationError("artifact object is invalid")
    if not hmac.compare_digest(key, canonical_artifact_key(declaration)):
        raise ArtifactVerificationError("artifact object is invalid")
    return key


def _aware(value: Any) -> datetime:
    if not isinstance(value, datetime) or value.tzinfo is None or value.utcoffset() is None:
        raise ArtifactVerificationError("artifact object authority is unavailable")
    return value.astimezone(timezone.utc)


class ArtifactObjectStorageVerificationAuthority:
    """Read the canonical model object once and issue an exact success receipt.

    Construction is explicit and opt-in.  ``ArtifactObjectStoreVerificationService``
    remains disabled when passed ``None``; this authority is only a concrete
    injected implementation of its existing protocol.
    """

    def __init__(self, *, storage: ArtifactObjectStorage | Any, bucket: str,
                 clock: Any = lambda: datetime.now(timezone.utc),
                 max_object_bytes: int = _DEFAULT_MAX_OBJECT_BYTES) -> None:
        if (not callable(getattr(storage, "get", None)) or not callable(clock) or
                type(max_object_bytes) is not int or max_object_bytes < 1):
            raise ArtifactVerificationError("artifact object authority is invalid")
        self._storage = storage
        self._bucket = _bucket(bucket)
        self._clock = clock
        self._max_object_bytes = max_object_bytes

    async def verify_artifact(self, declaration: ArtifactChecksumDeclaration) -> ArtifactVerificationReceipt:
        # Reconstruct the declaration at the authority boundary so a caller
        # cannot mutate a frozen dataclass with object.__setattr__.
        if type(declaration) is not ArtifactChecksumDeclaration:
            raise ArtifactVerificationError("artifact object is invalid")
        try:
            candidate = ArtifactChecksumDeclaration(**declaration.as_dict())
            key = _uri_key(candidate, self._bucket)
        except Exception:
            raise ArtifactVerificationError("artifact object is invalid") from None
        try:
            body = self._storage.get(key, bucket=self._bucket)
            body = await body if inspect.isawaitable(body) else body
        except Exception:
            # Missing, ACL, endpoint and transport errors deliberately share a
            # public outcome so credentials, keys and provider details never
            # escape into a report.
            raise ArtifactObjectStorageAuthorityUnavailable(
                "artifact object authority is unavailable") from None
        if type(body) is not bytes or not body or len(body) > self._max_object_bytes:
            raise ArtifactVerificationError("artifact object is invalid")
        observed = hashlib.sha256(body).hexdigest()
        if not hmac.compare_digest(observed, candidate.sha256):
            raise ArtifactVerificationError("artifact checksum mismatch")
        try:
            verified_at = _aware(self._clock())
        except Exception:
            raise ArtifactObjectStorageAuthorityUnavailable(
                "artifact object authority is unavailable") from None
        return ArtifactVerificationReceipt(
            tenant_id=candidate.tenant_id, env=candidate.env,
            model_version_id=candidate.model_version_id,
            training_run_id=candidate.training_run_id, artifact_uri=candidate.artifact_uri,
            sha256=candidate.sha256, verified=True,
            verified_at=verified_at.isoformat(), authority=_AUTHORITY,
            authority_version=_AUTHORITY_VERSION)


__all__ = [
    "ArtifactObjectStorage", "ArtifactObjectStorageVerificationAuthority",
    "ArtifactObjectStorageAuthorityUnavailable", "canonical_artifact_key",
]
