"""3H2-1 artifact checksum declarations never impersonate object-store reads."""
from __future__ import annotations

import pytest

from agent.intelligence.training.artifact_checksum import (
    ArtifactChecksumDeclaration, ArtifactChecksumError, ArtifactChecksumReport,
    ArtifactChecksumValidator,
)


def _declaration(**changes):
    value = {
        "tenant_id": "tenant-1", "env": "sim", "model_version_id": "model-v1",
        "training_run_id": "run-v1", "artifact_uri": "s3://map-models/tenant-1/run-v1/model.bin",
        "sha256": "a" * 64,
    }
    value.update(changes)
    return value


def _validator(**changes):
    value = {"tenant_id": "tenant-1", "env": "sim",
             "model_version_id": "model-v1", "training_run_id": "run-v1"}
    value.update(changes)
    return ArtifactChecksumValidator(**value)


def test_bound_checksum_declaration_is_explicitly_not_an_object_store_verification():
    report = _validator().validate(_declaration())
    assert report.declared is True
    assert report.object_store_verified is False
    assert report.reason == "checksum_declared_not_object_store_verified"
    assert report.as_dict()["sha256"] == "a" * 64


def test_public_report_cannot_be_constructed_with_forged_verification_conclusions():
    declaration = ArtifactChecksumDeclaration(**_declaration())
    with pytest.raises(TypeError):
        ArtifactChecksumReport(declaration, declared=False)
    with pytest.raises(TypeError):
        ArtifactChecksumReport(declaration, object_store_verified=True)
    with pytest.raises(TypeError):
        ArtifactChecksumReport(declaration, reason="object_read_succeeded")


@pytest.mark.parametrize("field,value", (
    ("tenant_id", "tenant-2"), ("env", "prod"),
    ("model_version_id", "model-v2"), ("training_run_id", "run-v2"),
))
def test_scope_mismatch_is_rejected(field, value):
    with pytest.raises(ArtifactChecksumError, match="scope mismatch"):
        _validator().validate(_declaration(**{field: value}))


@pytest.mark.parametrize("sha256", (
    "A" * 64, "sha256:" + "a" * 64, "a" * 63, "g" * 64,
))
def test_only_a_lowercase_sha256_digest_is_accepted(sha256):
    with pytest.raises(ArtifactChecksumError, match="checksum"):
        ArtifactChecksumDeclaration(**_declaration(sha256=sha256))


@pytest.mark.parametrize("uri", (
    "https://models.example/model.bin", "s3://user:pass@map-models/model.bin",
    "s3://map-models/model.bin?token=do-not-leak",
    "s3://map-models/model.bin#secret=do-not-leak",
    "s3://map-models/secret-artifacts/model.bin",
))
def test_credential_shaped_or_unbounded_uris_are_rejected_without_echoing_them(uri):
    with pytest.raises(ArtifactChecksumError, match="artifact URI") as error:
        ArtifactChecksumDeclaration(**_declaration(artifact_uri=uri))
    assert "do-not-leak" not in str(error.value)


def test_mapping_requires_an_exact_secret_free_schema():
    value = _declaration(secret_token="do-not-leak")
    with pytest.raises(ArtifactChecksumError, match="declaration is invalid") as error:
        _validator().validate(value)
    assert "do-not-leak" not in str(error.value)


@pytest.mark.parametrize("field,value", (
    ("tenant_id", "token=do-not-leak"),
    ("model_version_id", "https://models.example/v1"),
    ("training_run_id", "operator@host"),
    ("tenant_id", "x" * 257),
    ("model_version_id", "model\x00v1"),
))
def test_scope_identities_reject_secrets_urls_userinfo_controls_and_unbounded_values(field, value):
    with pytest.raises(ArtifactChecksumError, match="identity") as error:
        ArtifactChecksumDeclaration(**_declaration(**{field: value}))
    assert "do-not-leak" not in str(error.value)


@pytest.mark.parametrize("uri", (
    "s3://map-models/", "s3://map-models/path\\model.bin",
    "s3://map-models/path\x00model.bin",
))
def test_uri_requires_a_non_root_non_control_object_identity(uri):
    with pytest.raises(ArtifactChecksumError, match="artifact URI"):
        ArtifactChecksumDeclaration(**_declaration(artifact_uri=uri))
