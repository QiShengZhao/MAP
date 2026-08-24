"""3H2 concrete ObjectStorage byte-verification authority, without real S3."""
from __future__ import annotations

import hashlib
from datetime import datetime, timezone

import pytest

from agent.intelligence.training.artifact_checksum import ArtifactChecksumDeclaration
from agent.intelligence.training.artifact_object_storage_authority import (
    ArtifactObjectStorageVerificationAuthority,
)
from agent.intelligence.training.artifact_verification import (
    ArtifactObjectStoreVerificationService,
)


NOW = datetime(2026, 8, 24, 12, tzinfo=timezone.utc)
PAYLOAD = b"model-artifact-bytes-v1"


def _declaration(*, uri: str | None = None, sha256: str | None = None, **changes):
    value = {
        "tenant_id": "tenant-1", "env": "sim", "model_version_id": "model-v1",
        "training_run_id": "run-v1",
        "artifact_uri": (uri or
            "s3://map-models/models/tenant-1/env/sim/versions/model-v1/runs/run-v1/artifact.bin"),
        "sha256": sha256 or hashlib.sha256(PAYLOAD).hexdigest(),
    }
    value.update(changes)
    return ArtifactChecksumDeclaration(**value)


class _Storage:
    def __init__(self, value=PAYLOAD):
        self.value = value
        self.calls: list[tuple[str, str]] = []
        self.list_calls = 0
        self.head_calls = 0

    async def get(self, key, *, bucket):
        self.calls.append((key, bucket))
        if isinstance(self.value, Exception):
            raise self.value
        return self.value

    async def list(self, *_args, **_kwargs):
        self.list_calls += 1
        raise AssertionError("prefix/list is forbidden")

    async def exists(self, *_args, **_kwargs):
        self.head_calls += 1
        raise AssertionError("GET establishes exact-object presence")


def _authority(storage, **kwargs):
    return ArtifactObjectStorageVerificationAuthority(
        storage=storage, bucket="map-models", clock=lambda: NOW, **kwargs)


@pytest.mark.asyncio
@pytest.mark.parametrize("scheme", ("s3", "minio"))
async def test_exact_canonical_get_hashes_real_bytes_and_returns_strict_receipt(scheme):
    storage = _Storage()
    declaration = _declaration(uri=(
        f"{scheme}://map-models/models/tenant-1/env/sim/versions/model-v1/runs/run-v1/artifact.bin"))
    receipt = await _authority(storage).verify_artifact(declaration)
    assert storage.calls == [(
        "models/tenant-1/env/sim/versions/model-v1/runs/run-v1/artifact.bin", "map-models")]
    assert storage.list_calls == storage.head_calls == 0
    assert receipt.as_dict() == {
        **declaration.as_dict(), "verified": True,
        "verified_at": "2026-08-24T12:00:00+00:00",
        "authority": "object-storage-sha256", "authority_version": "v1",
    }
    report = await ArtifactObjectStoreVerificationService(_authority(storage)).verify(declaration)
    assert report.object_store_verified is True


@pytest.mark.asyncio
@pytest.mark.parametrize("uri", (
    "s3://other-bucket/models/tenant-1/env/sim/versions/model-v1/runs/run-v1/artifact.bin",
    "s3://map-models/models/tenant-1/env/prod/versions/model-v1/runs/run-v1/artifact.bin",
    "s3://map-models/models/tenant-1/env/sim/versions/model-v1/runs/run-v1/other.bin",
    "s3://map-models/models/tenant-1/env/sim/versions/model-v1/runs/run-v1/artifact.bin/extra",
))
async def test_noncanonical_or_cross_scope_uri_fails_before_any_storage_call(uri):
    storage = _Storage()
    declaration = _declaration(uri=uri)
    with pytest.raises(ValueError, match="artifact object is invalid"):
        await _authority(storage).verify_artifact(declaration)
    report = await ArtifactObjectStoreVerificationService(_authority(storage)).verify(declaration)
    assert report.reason == "artifact_verification_receipt_invalid"
    assert storage.calls == []


@pytest.mark.asyncio
@pytest.mark.parametrize("value", (
    b"", b"different bytes", "not-bytes", bytearray(b"mutable"),
))
async def test_empty_bad_bytes_type_or_checksum_data_is_receipt_invalid_without_leaking(value):
    storage = _Storage(value)
    declaration = _declaration()
    with pytest.raises(ValueError) as error:
        await _authority(storage).verify_artifact(declaration)
    assert "do-not-leak" not in str(error.value)
    report = await ArtifactObjectStoreVerificationService(_authority(storage)).verify(declaration)
    assert report.object_store_verified is False
    assert report.reason == "artifact_verification_receipt_invalid"
    assert "do-not-leak" not in repr(report.as_dict())


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", (
    FileNotFoundError("s3 key=secret-do-not-leak"),
    PermissionError("authorization=do-not-leak"),
    OSError("endpoint token=do-not-leak"),
))
async def test_missing_acl_or_network_is_authority_unavailable_and_secret_free(failure):
    storage = _Storage(failure)
    declaration = _declaration()
    with pytest.raises(Exception) as error:
        await _authority(storage).verify_artifact(declaration)
    assert str(error.value) == "artifact object authority is unavailable"
    assert "do-not-leak" not in str(error.value)
    report = await ArtifactObjectStoreVerificationService(_authority(storage)).verify(declaration)
    assert report.object_store_verified is False
    assert report.reason == "artifact_verification_authority_unavailable"
    assert "do-not-leak" not in repr(report.as_dict())


@pytest.mark.asyncio
async def test_size_limit_and_declared_checksum_mismatch_fail_closed():
    storage = _Storage(PAYLOAD)
    with pytest.raises(ValueError, match="artifact object is invalid"):
        await _authority(storage, max_object_bytes=len(PAYLOAD) - 1).verify_artifact(_declaration())
    with pytest.raises(ValueError, match="artifact checksum mismatch"):
        await _authority(storage).verify_artifact(_declaration(sha256="0" * 64))
    report = await ArtifactObjectStoreVerificationService(_authority(storage)).verify(
        _declaration(sha256="0" * 64))
    assert report.reason == "artifact_verification_receipt_invalid"


@pytest.mark.asyncio
async def test_constructor_is_explicit_and_aware_clock_is_required():
    with pytest.raises(ValueError, match="artifact object authority is invalid"):
        ArtifactObjectStorageVerificationAuthority(storage=object(), bucket="map-models")
    storage = _Storage()
    bad_clock = ArtifactObjectStorageVerificationAuthority(
        storage=storage, bucket="map-models", clock=lambda: datetime(2026, 8, 24, 12))
    with pytest.raises(Exception, match="artifact object authority is unavailable"):
        await bad_clock.verify_artifact(_declaration())
    report = await ArtifactObjectStoreVerificationService(bad_clock).verify(_declaration())
    assert report.reason == "artifact_verification_authority_unavailable"
