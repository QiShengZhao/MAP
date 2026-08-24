"""3E3/3H2 durable Registry admission through the concrete byte authority."""
from __future__ import annotations

import hashlib
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from agent.intelligence.model_registry.artifact_admission import (
    ModelRegistryArtifactAdmissionService,
)
from agent.intelligence.model_registry.service import BenchmarkEvidence, ModelAdmissionError
from agent.intelligence.training.artifact_object_storage_authority import (
    ArtifactObjectStorageVerificationAuthority,
)
from agent.intelligence.training.artifact_verification import (
    ArtifactObjectStoreVerificationService,
)
from app.domain.model_registry_models import Model, ModelArtifact, ModelDeployment, ModelVersion


PAYLOAD = b"registered-model-artifact-v1"
URI = "s3://map-models/models/tenant-1/env/sim/versions/version-1/runs/run-1/artifact.bin"


class _Storage:
    def __init__(self, value=PAYLOAD):
        self.value = value
        self.calls: list[tuple[str, str]] = []

    async def get(self, key, *, bucket):
        self.calls.append((key, bucket))
        if isinstance(self.value, Exception):
            raise self.value
        return self.value


def _verifier(storage=PAYLOAD):
    return ArtifactObjectStoreVerificationService(
        ArtifactObjectStorageVerificationAuthority(
            storage=_Storage(storage), bucket="map-models"))


def _admission(session, verifier, *, authority="object-storage-sha256", authority_version="v1"):
    return ModelRegistryArtifactAdmissionService(
        session, artifact_verifier=verifier,
        authority=authority, authority_version=authority_version)


def _suite(**overrides):
    payload = {"id": "eval-suite-1"}
    payload.update(overrides)
    return SimpleNamespace(**payload)


def _benchmarks(**overrides):
    payload = dict(
        eval_suite_id="eval-suite-1", benchmark_name="held-out", metric_name="accuracy",
        passed=True, score=.95, threshold=.9, evidence={"run_id": "eval-1"},
        tenant_id="tenant-1", env="sim")
    payload.update(overrides)
    return [BenchmarkEvidence(**payload)]


async def _seed(session, *, artifact_uri=URI, content_hash=None, artifact_lineage=None):
    model = Model(id="model-1", tenant_id="tenant-1", env="sim", version=1,
                  name="model", model_type="fine_tuned", status="active")
    version = ModelVersion(id="version-1", model_id=model.id, tenant_id="tenant-1", env="sim",
                           version=1, model_ref="model-v1", status="draft", is_routable=False)
    artifact = ModelArtifact(
        id="artifact-1", model_version_id=version.id, tenant_id="tenant-1", env="sim",
        version=1, artifact_uri=artifact_uri,
        content_hash=content_hash or hashlib.sha256(PAYLOAD).hexdigest(), status="pending",
        lineage=artifact_lineage if artifact_lineage is not None else {"training_run_id": "run-1"})
    session.add_all((model, version, artifact))
    await session.commit()
    return version, artifact


@pytest.mark.asyncio
async def test_registry_artifact_exact_bytes_are_required_before_evaluated_and_persisted(db_engine):
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as session:
        await _seed(session)
        storage = _Storage()
        verifier = ArtifactObjectStoreVerificationService(
            ArtifactObjectStorageVerificationAuthority(storage=storage, bucket="map-models"))
        receipt = await _admission(session, verifier).admit(
                tenant_id="tenant-1", env="sim", model_version_id="version-1",
                artifact_id="artifact-1", training_run_id="run-1",
                eval_suite=_suite(), benchmarks=_benchmarks())
        assert receipt.status == "evaluated" and receipt.is_routable is True
        assert storage.calls == [(
            "models/tenant-1/env/sim/versions/version-1/runs/run-1/artifact.bin", "map-models")]

    async with factory() as fresh:
        version = await fresh.get(ModelVersion, "version-1")
        artifact = await fresh.get(ModelArtifact, "artifact-1")
        assert version.status == "evaluated" and version.is_routable is True
        assert artifact.status == "verified"
        assert version.lineage["artifact_checksum"]["sha256"] == hashlib.sha256(PAYLOAD).hexdigest()
        first_envelope = dict(version.lineage["artifact_checksum"])
    async with factory() as replay_session:
        replay_storage = _Storage(b"would-be-a-second-read")
        replay_verifier = ArtifactObjectStoreVerificationService(
            ArtifactObjectStorageVerificationAuthority(
                storage=replay_storage, bucket="map-models"))
        replay = await _admission(replay_session, replay_verifier).admit(
                tenant_id="tenant-1", env="sim", model_version_id="version-1",
                artifact_id="artifact-1", training_run_id="run-1",
                eval_suite=_suite(), benchmarks=_benchmarks())
        assert replay.status == "evaluated" and replay.is_routable is True
        assert replay_storage.calls == []  # durable exact replay never re-reads bytes
    async with factory() as checked:
        version = await checked.get(ModelVersion, "version-1")
        assert version.lineage["artifact_checksum"] == first_envelope


@pytest.mark.asyncio
@pytest.mark.parametrize("verifier, reason", (
    (ArtifactObjectStoreVerificationService(None), "artifact_verification_authority_missing"),
    (_verifier(FileNotFoundError("token=do-not-leak")), "artifact_verification_authority_unavailable"),
    (_verifier(b"wrong-bytes"), "artifact_verification_receipt_invalid"),
    (ArtifactObjectStoreVerificationService(lambda _decl: True),
     "artifact_verification_receipt_invalid"),
))
async def test_authority_failures_leave_registry_state_deployment_and_audit_untouched(
        db_session, verifier, reason):
    await _seed(db_session)
    deployment = ModelDeployment(
        id="deployment-1", model_version_id="version-1", tenant_id="tenant-1", env="sim",
        version=1, name="model-v1", status="registered")
    db_session.add(deployment)
    await db_session.commit()
    service = _admission(db_session, verifier)
    with pytest.raises(ModelAdmissionError, match=reason) as error:
        await service.admit(tenant_id="tenant-1", env="sim", model_version_id="version-1",
                            artifact_id="artifact-1", training_run_id="run-1",
                            eval_suite=_suite(), benchmarks=_benchmarks())
    assert "do-not-leak" not in str(error.value)
    version = await db_session.get(ModelVersion, "version-1")
    artifact = await db_session.get(ModelArtifact, "artifact-1")
    assert (version.status, version.is_routable, version.lineage, artifact.status) == (
        "draft", False, {}, "pending")
    assert await db_session.scalar(select(func.count()).select_from(ModelDeployment)) == 1
    assert (await db_session.get(ModelDeployment, "deployment-1")).status == "registered"


@pytest.mark.asyncio
async def test_cross_scope_or_other_artifact_binding_is_rejected_before_authority(db_session):
    version, artifact = await _seed(db_session)
    version_id = version.id
    artifact_id = artifact.id
    other = ModelArtifact(
        id="artifact-2", model_version_id=version.id, tenant_id="tenant-1", env="sim", version=1,
        artifact_uri=URI.replace("run-1", "run-2"), content_hash=hashlib.sha256(PAYLOAD).hexdigest(),
        status="pending", lineage={"training_run_id": "run-2"})
    db_session.add(other)
    await db_session.commit()
    storage = _Storage()
    service = _admission(
        db_session, ArtifactObjectStoreVerificationService(
            ArtifactObjectStorageVerificationAuthority(storage=storage, bucket="map-models")))
    with pytest.raises(ModelAdmissionError, match="artifact scope"):
        await service.admit(tenant_id="tenant-1", env="sim", model_version_id="version-1",
                            artifact_id=artifact_id, training_run_id="run-2",
                            eval_suite=_suite(), benchmarks=_benchmarks())
    assert storage.calls == []
    assert (await db_session.get(ModelVersion, version_id)).status == "draft"


@pytest.mark.asyncio
async def test_receipt_for_another_registry_artifact_cannot_admit_this_version(db_session):
    await _seed(db_session)

    class _ForeignArtifactAuthority:
        async def verify_artifact(self, declaration):
            return {
                **declaration.as_dict(),
                "artifact_uri": declaration.artifact_uri.replace("run-1", "run-2"),
                "verified": True, "verified_at": "2026-08-24T12:00:00+00:00",
                "authority": "object-storage-sha256", "authority_version": "v1",
            }

    service = _admission(db_session, ArtifactObjectStoreVerificationService(
        _ForeignArtifactAuthority()))
    with pytest.raises(ModelAdmissionError, match="artifact_verification_receipt_invalid"):
        await service.admit(tenant_id="tenant-1", env="sim", model_version_id="version-1",
                            artifact_id="artifact-1", training_run_id="run-1",
                            eval_suite=_suite(), benchmarks=_benchmarks())
    version = await db_session.get(ModelVersion, "version-1")
    artifact = await db_session.get(ModelArtifact, "artifact-1")
    assert (version.status, version.is_routable, artifact.status) == ("draft", False, "pending")


@pytest.mark.asyncio
async def test_durable_admission_identity_conflicts_before_verifier_and_never_overwrites_envelope(
        db_engine):
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as initial:
        await _seed(initial)
        await _admission(initial, _verifier()).admit(
            tenant_id="tenant-1", env="sim", model_version_id="version-1",
            artifact_id="artifact-1", training_run_id="run-1",
            eval_suite=_suite(), benchmarks=_benchmarks())
    async with factory() as read_first_envelope:
        version = await read_first_envelope.get(ModelVersion, "version-1")
        original_envelope = dict(version.lineage["artifact_checksum"])
    async with factory() as reject_authority_mutation:
        storage = _Storage()
        with pytest.raises(ModelAdmissionError, match="artifact admission conflicts"):
            await _admission(
                reject_authority_mutation,
                ArtifactObjectStoreVerificationService(
                    ArtifactObjectStorageVerificationAuthority(storage=storage, bucket="map-models")),
                authority="alternate-verifier").admit(
                    tenant_id="tenant-1", env="sim", model_version_id="version-1",
                    artifact_id="artifact-1", training_run_id="run-1",
                    eval_suite=_suite(), benchmarks=_benchmarks())
        assert storage.calls == []

    async with factory() as mutate:
        version = await mutate.get(ModelVersion, "version-1")
        artifact = await mutate.get(ModelArtifact, "artifact-1")
        # Simulate an out-of-band ORM rewrite after admission.  The mutable row
        # may now differ, but the durable first-success identity must not.
        artifact.artifact_uri = URI.replace("run-1", "run-2")
        artifact.content_hash = hashlib.sha256(b"rotated-artifact").hexdigest()
        artifact.lineage = {"training_run_id": "run-2"}
        mutate.add(ModelArtifact(
            id="artifact-2", model_version_id="version-1", tenant_id="tenant-1", env="sim",
            version=1, artifact_uri=URI.replace("run-1", "run-3"),
            content_hash=hashlib.sha256(PAYLOAD).hexdigest(), status="verified",
            lineage={"training_run_id": "run-3"}))
        await mutate.commit()

    async with factory() as verify_conflicts:
        storage = _Storage()
        service = _admission(verify_conflicts, ArtifactObjectStoreVerificationService(
            ArtifactObjectStorageVerificationAuthority(storage=storage, bucket="map-models")))
        for artifact_id, run_id in (("artifact-1", "run-2"), ("artifact-2", "run-3")):
            with pytest.raises(ModelAdmissionError, match="artifact admission conflicts"):
                await service.admit(tenant_id="tenant-1", env="sim", model_version_id="version-1",
                                    artifact_id=artifact_id, training_run_id=run_id,
                                    eval_suite=_suite(), benchmarks=_benchmarks())
        assert storage.calls == []
        version = await verify_conflicts.get(ModelVersion, "version-1")
        assert version.lineage["artifact_checksum"] == original_envelope

    async with factory() as malformed:
        version = await malformed.get(ModelVersion, "version-1")
        version.lineage = {"artifact_checksum": {**original_envelope, "unexpected": "x"}}
        await malformed.commit()
    async with factory() as reject_malformed:
        storage = _Storage()
        with pytest.raises(ModelAdmissionError, match="artifact admission conflicts"):
            await _admission(reject_malformed, ArtifactObjectStoreVerificationService(
                ArtifactObjectStorageVerificationAuthority(storage=storage, bucket="map-models"))).admit(
                    tenant_id="tenant-1", env="sim", model_version_id="version-1",
                    artifact_id="artifact-1", training_run_id="run-2",
                    eval_suite=_suite(), benchmarks=_benchmarks())
        assert storage.calls == []
    async with factory() as remove_fields:
        version = await remove_fields.get(ModelVersion, "version-1")
        version.lineage = {"artifact_checksum": {"artifact_id": "artifact-1"}}
        await remove_fields.commit()
    async with factory() as reject_missing:
        storage = _Storage()
        with pytest.raises(ModelAdmissionError, match="artifact admission conflicts"):
            await _admission(reject_missing, ArtifactObjectStoreVerificationService(
                ArtifactObjectStorageVerificationAuthority(storage=storage, bucket="map-models"))).admit(
                    tenant_id="tenant-1", env="sim", model_version_id="version-1",
                    artifact_id="artifact-1", training_run_id="run-2",
                    eval_suite=_suite(), benchmarks=_benchmarks())
        assert storage.calls == []


@pytest.mark.asyncio
async def test_replay_binds_canonical_eval_and_benchmark_identity_before_byte_read(db_engine):
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    async with factory() as initial:
        await _seed(initial)
        await _admission(initial, _verifier()).admit(
            tenant_id="tenant-1", env="sim", model_version_id="version-1",
            artifact_id="artifact-1", training_run_id="run-1",
            eval_suite=_suite(), benchmarks=_benchmarks())
    async with factory() as read_envelope:
        version = await read_envelope.get(ModelVersion, "version-1")
        original_envelope = dict(version.lineage["artifact_checksum"])

    variants = (
        (_suite(id="eval-suite-2"), _benchmarks(), None),
        (_suite(), _benchmarks(threshold=.91), None),
        (_suite(), _benchmarks(score=.96), None),
        (_suite(), _benchmarks(passed=False), None),
        (_suite(), _benchmarks(evidence={"run_id": "eval-2"}), None),
        (_suite(), _benchmarks(), ("different-required",)),
        (_suite(), _benchmarks(tenant_id="tenant-2"), None),
        (_suite(), _benchmarks(env="prod"), None),
    )
    for suite, benchmarks, required in variants:
        async with factory() as replay:
            storage = _Storage()
            with pytest.raises(ModelAdmissionError, match="artifact admission conflicts"):
                await _admission(replay, ArtifactObjectStoreVerificationService(
                    ArtifactObjectStorageVerificationAuthority(storage=storage, bucket="map-models"))).admit(
                        tenant_id="tenant-1", env="sim", model_version_id="version-1",
                        artifact_id="artifact-1", training_run_id="run-1",
                        eval_suite=suite, benchmarks=benchmarks, required_benchmarks=required)
            assert storage.calls == []
    async with factory() as exact_replay:
        storage = _Storage()
        receipt = await _admission(exact_replay, ArtifactObjectStoreVerificationService(
            ArtifactObjectStorageVerificationAuthority(storage=storage, bucket="map-models"))).admit(
                tenant_id="tenant-1", env="sim", model_version_id="version-1",
                artifact_id="artifact-1", training_run_id="run-1",
                eval_suite=_suite(), benchmarks=_benchmarks())
        assert receipt.status == "evaluated" and storage.calls == []
    async with factory() as check:
        version = await check.get(ModelVersion, "version-1")
        assert version.lineage["artifact_checksum"] == original_envelope


@pytest.mark.asyncio
@pytest.mark.parametrize("bad", (
    _benchmarks(score=float("nan")), _benchmarks(score=float("inf")),
    _benchmarks(passed=1), _benchmarks(evidence={"secret_token": "x"}),
    _benchmarks(evidence={"run_id": object()}),
    [SimpleNamespace(**(_benchmarks()[0].__dict__ | {"passed": "false"}))],
    [SimpleNamespace(**(_benchmarks()[0].__dict__ | {"required": "false"}))],
))
async def test_nonfinite_bool_or_nonjson_secret_benchmark_identity_is_rejected_before_byte_read(
        db_session, bad):
    await _seed(db_session)
    storage = _Storage()
    with pytest.raises(ModelAdmissionError, match="artifact admission identity is invalid"):
        await _admission(db_session, ArtifactObjectStoreVerificationService(
            ArtifactObjectStorageVerificationAuthority(storage=storage, bucket="map-models"))).admit(
                tenant_id="tenant-1", env="sim", model_version_id="version-1",
                artifact_id="artifact-1", training_run_id="run-1",
                eval_suite=_suite(), benchmarks=bad)
    assert storage.calls == []
