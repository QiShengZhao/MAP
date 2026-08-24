"""3H2-1 injected object-store verification authority seam."""
from __future__ import annotations

import pytest

from agent.intelligence.training.artifact_checksum import ArtifactChecksumDeclaration
from agent.intelligence.training.artifact_verification import (
    ArtifactObjectStoreVerificationService, ArtifactVerificationReport,
)


def _declaration():
    return ArtifactChecksumDeclaration(
        tenant_id="tenant-1", env="sim", model_version_id="model-v1",
        training_run_id="run-v1", artifact_uri="s3://map-models/tenant-1/run-v1/model.bin",
        sha256="a" * 64)


def _receipt(declaration, **changes):
    value = {
        **declaration.as_dict(), "verified": True,
        "verified_at": "2026-08-24T12:00:00+00:00",
        "authority": "model-store-verifier", "authority_version": "v1",
    }
    value.update(changes)
    return value


class _Authority:
    def __init__(self, value):
        self.value = value
        self.calls = 0

    def verify_artifact(self, declaration):
        self.calls += 1
        return self.value(declaration) if callable(self.value) else self.value


@pytest.mark.asyncio
async def test_strict_authority_receipt_is_the_only_path_to_object_store_verified():
    declaration = _declaration()
    authority = _Authority(lambda value: _receipt(value))
    report = await ArtifactObjectStoreVerificationService(authority).verify(declaration)
    assert authority.calls == 1
    assert report.verified is True and report.object_store_verified is True
    assert report.reason == "artifact_object_store_verified"
    assert report.receipt.authority == "model-store-verifier"


@pytest.mark.asyncio
async def test_missing_authority_does_not_promote_a_declaration_to_verified():
    report = await ArtifactObjectStoreVerificationService(None).verify(_declaration())
    assert report.verified is False and report.object_store_verified is False
    assert report.reason == "artifact_verification_authority_missing"


@pytest.mark.asyncio
async def test_boolean_authority_output_is_not_a_verification_receipt():
    report = await ArtifactObjectStoreVerificationService(_Authority(True)).verify(_declaration())
    assert report.verified is False and report.object_store_verified is False
    assert report.reason == "artifact_verification_receipt_invalid"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", (
    {"tenant_id": "tenant-2"}, {"verified": 1}, {"verified": False},
    {"verified_at": "2026-08-24T12:00:00"},
    {"authority": "token=do-not-leak"}, {"authority_version": "v1@host"},
    {"secret_token": "do-not-leak"},
))
async def test_bad_scope_boolean_time_or_secret_shaped_receipt_fails_closed(change):
    declaration = _declaration()
    report = await ArtifactObjectStoreVerificationService(
        _Authority(lambda value: _receipt(value, **change))).verify(declaration)
    assert report.verified is False and report.object_store_verified is False
    assert report.reason == "artifact_verification_receipt_invalid"
    assert "do-not-leak" not in repr(report.as_dict())


@pytest.mark.asyncio
async def test_authority_exception_is_stable_and_secret_free():
    def explode(_declaration):
        raise RuntimeError("token=do-not-leak")

    report = await ArtifactObjectStoreVerificationService(_Authority(explode)).verify(_declaration())
    assert report.reason == "artifact_verification_authority_unavailable"
    assert report.object_store_verified is False
    assert "do-not-leak" not in repr(report.as_dict())


def test_public_verification_report_cannot_be_constructed_as_verified():
    declaration = _declaration()
    with pytest.raises(TypeError):
        ArtifactVerificationReport(declaration, verified=True)
    with pytest.raises(TypeError):
        ArtifactVerificationReport(declaration, object_store_verified=True)
