"""3E0-2 Dataset Factory: governance-first deterministic pipeline tests."""
from dataclasses import dataclass
from datetime import datetime

import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from agent.intelligence.dataset.factory import (
    DatasetApprovalError,
    DatasetFactory,
    DatasetFrozenError,
    DatasetRepository,
    RawSample,
    UnknownPIIType,
    assert_no_dataset_leakage,
)
from agent.intelligence.governance.consent import ConsentViolation
from app.domain.dataset_models import Dataset, DatasetSample, DatasetSplit, DatasetVersion


def _raw(**overrides) -> RawSample:
    payload = dict(
        sample_id="s-1", tenant_id="tenant-1", env="sim",
        source="trajectory", consent_scope="shared_models",
        payload={"intent": "refund", "email": "alice@example.test"},
        pii_types=("email",), trajectory_id="traj-1", quality_score=0.9,
        label_source="human", retention="90d",
        created_at=datetime(2026, 8, 23))
    payload.update(overrides)
    return RawSample(**payload)


@dataclass
class _MemoryManifestStore:
    writes: list[tuple[str, bytes]]

    def __init__(self):
        self.writes = []

    async def put_manifest(self, key: str, body: bytes) -> None:
        self.writes.append((key, body))


@pytest.mark.asyncio
async def test_factory_runs_all_stages_and_persists_redaction_version():
    store = _MemoryManifestStore()
    result = await DatasetFactory(manifest_store=store).build(
        tenant_id="tenant-1", env="sim", dataset_name="refund-sft",
        dataset_type="sft", samples=[_raw()])

    assert result.stage_names == (
        "raw", "filtering", "privacy", "dedup", "quality", "labeling",
        "evaluation", "version")
    assert result.samples[0].redaction_version == "pii-v1"
    assert result.samples[0].payload["email"] == "[REDACTED:email]"
    assert result.manifest_hash
    assert [stage for stage, _body in store.writes] == [
        "tenant-1/sim/refund-sft/raw.json", "tenant-1/sim/refund-sft/filtering.json",
        "tenant-1/sim/refund-sft/privacy.json", "tenant-1/sim/refund-sft/dedup.json",
        "tenant-1/sim/refund-sft/quality.json", "tenant-1/sim/refund-sft/labeling.json",
        "tenant-1/sim/refund-sft/evaluation.json", "tenant-1/sim/refund-sft/version.json"]


@pytest.mark.asyncio
async def test_duplicate_input_order_has_identical_manifest_and_bytes():
    first_store = _MemoryManifestStore()
    second_store = _MemoryManifestStore()
    samples = [_raw(), _raw(sample_id="s-2", payload={"intent": "return"})]
    first = await DatasetFactory(manifest_store=first_store).build(
        tenant_id="tenant-1", env="sim", dataset_name="refund-sft",
        dataset_type="sft", samples=samples)
    second = await DatasetFactory(manifest_store=second_store).build(
        tenant_id="tenant-1", env="sim", dataset_name="refund-sft",
        dataset_type="sft", samples=list(reversed(samples)))
    assert first.manifest_hash == second.manifest_hash
    assert [body for _key, body in first_store.writes] == [
        body for _key, body in second_store.writes]


@pytest.mark.asyncio
async def test_shared_training_is_hard_gated_and_absent_is_analysis_only():
    with pytest.raises(ConsentViolation):
        await DatasetFactory().build(
            tenant_id="tenant-1", env="sim", dataset_name="shared",
            dataset_type="sft", samples=[_raw(consent_scope="absent")])

    result = await DatasetFactory().build(
        tenant_id="tenant-1", env="sim", dataset_name="analysis",
        dataset_type="evaluation", mode="analysis",
        samples=[_raw(consent_scope="absent")])
    assert result.training_eligible is False


@pytest.mark.asyncio
async def test_tenant_training_allows_own_models_but_mode_is_fail_loud():
    result = await DatasetFactory().build(
        tenant_id="tenant-1", env="sim", dataset_name="private",
        dataset_type="sft", mode="tenant_training",
        samples=[_raw(consent_scope="own_models")])
    assert result.training_eligible is True
    with pytest.raises(ValueError, match="unsupported factory mode"):
        await DatasetFactory().build(
            tenant_id="tenant-1", env="sim", dataset_name="bad-mode",
            dataset_type="sft", mode="private_training", samples=[_raw()])


@pytest.mark.asyncio
async def test_dataset_type_and_callback_outputs_fail_loud():
    with pytest.raises(ValueError, match="unsupported dataset_type"):
        await DatasetFactory().build(
            tenant_id="tenant-1", env="sim", dataset_name="bad-type",
            dataset_type="unknown", samples=[_raw()])
    with pytest.raises(ValueError, match="empty label"):
        await DatasetFactory(labeler=lambda _sample: "").build(
            tenant_id="tenant-1", env="sim", dataset_name="bad-label",
            dataset_type="sft", samples=[_raw()])
    with pytest.raises(ValueError, match="empty status"):
        await DatasetFactory(evaluator=lambda _sample: " ").build(
            tenant_id="tenant-1", env="sim", dataset_name="bad-eval",
            dataset_type="sft", samples=[_raw()])
    with pytest.raises(ValueError, match="redaction_version"):
        DatasetFactory(redaction_version=" ")


@pytest.mark.asyncio
async def test_unknown_pii_type_fails_loud_before_store_write():
    store = _MemoryManifestStore()
    with pytest.raises(UnknownPIIType, match="tax_id"):
        await DatasetFactory(manifest_store=store).build(
            tenant_id="tenant-1", env="sim", dataset_name="bad",
            dataset_type="sft", samples=[_raw(pii_types=("tax_id",))])
    assert store.writes == []


@pytest.mark.asyncio
async def test_quality_filter_is_deterministic_and_manifest_records_exclusion():
    result = await DatasetFactory().build(
        tenant_id="tenant-1", env="sim", dataset_name="quality",
        dataset_type="sft", min_quality_score=0.8,
        samples=[_raw(), _raw(sample_id="low", quality_score=0.2)])
    assert [sample.sample_id for sample in result.samples] == ["s-1"]
    assert result.manifests["quality"].excluded_sample_ids == ("low",)


@pytest.mark.asyncio
async def test_repository_rejects_writes_to_frozen_version(db_session):
    repo = DatasetRepository(db_session)
    dataset = await repo.create_dataset(
        tenant_id="tenant-1", name="repo", dataset_type="sft")
    version = await repo.create_version(
        dataset_id=dataset.id, tenant_id="tenant-1", env="sim",
        manifest_uri="s3://datasets/repo/version.json",
        manifest_hash="b" * 64)
    with pytest.raises(DatasetApprovalError):
        await repo.freeze_version(version.id)
    await repo.approve_version(
        version.id, approved_by="reviewer-1", reason="leakage reviewed",
        proposal_ref="proposal-3e0-3")
    await repo.freeze_version(version.id)
    assert version.approved_by == "reviewer-1"
    assert version.approval_reason == "leakage reviewed"
    assert version.proposal_ref == "proposal-3e0-3"
    with pytest.raises(DatasetFrozenError):
        await repo.update_version(version.id, sample_count=2)


@pytest.mark.asyncio
async def test_repository_persists_factory_result_without_payload_and_replays_across_sessions(
        db_engine):
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    result = await DatasetFactory().build(
        tenant_id="tenant-1", env="sim", dataset_name="refund-sft",
        dataset_type="sft", samples=[_raw()])
    manifest_uri = "datasets/tenant-1/sim/refund-sft/v1/manifest.json"
    async with factory() as session:
        version = await DatasetRepository(session).persist_factory_result(
            tenant_id="tenant-1", env="sim", dataset_name="refund-sft",
            dataset_type="sft", version=1, manifest_uri=manifest_uri,
            result=result)
        assert (version.tenant_id, version.env, version.manifest_hash, version.status) == (
            "tenant-1", "sim", result.manifest_hash, "draft")

    async with factory() as fresh:
        version = await fresh.scalar(select(DatasetVersion))
        dataset = await fresh.scalar(select(Dataset))
        split = await fresh.scalar(select(DatasetSplit))
        sample = await fresh.scalar(select(DatasetSample))
        assert (dataset.tenant_id, dataset.name, dataset.dataset_type) == (
            "tenant-1", "refund-sft", "sft")
        assert (split.name, split.sample_count, split.manifest_uri) == (
            "train", 1, manifest_uri)
        assert sample.dataset_version_id == version.id
        assert sample.metadata_json == {
            "evaluation_status": "not_evaluated", "pii_types": ["email"]}
        assert "payload" not in sample.metadata_json
        assert "alice@example.test" not in str(sample.metadata_json)

    async with factory() as replay:
        replayed = await DatasetRepository(replay).persist_factory_result(
            tenant_id="tenant-1", env="sim", dataset_name="refund-sft",
            dataset_type="sft", version=1, manifest_uri=manifest_uri,
            result=result)
        assert replayed.id == version.id
    async with factory() as checked:
        assert await checked.scalar(select(func.count()).select_from(Dataset)) == 1
        assert await checked.scalar(select(func.count()).select_from(DatasetVersion)) == 1
        assert await checked.scalar(select(func.count()).select_from(DatasetSplit)) == 1
        assert await checked.scalar(select(func.count()).select_from(DatasetSample)) == 1


@pytest.mark.asyncio
async def test_factory_registry_conflicts_preflight_before_any_mutation(db_engine):
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    initial = await DatasetFactory().build(
        tenant_id="tenant-1", env="sim", dataset_name="refund-sft",
        dataset_type="sft", samples=[_raw()])
    manifest_uri = "datasets/tenant-1/sim/refund-sft/v1/manifest.json"
    async with factory() as session:
        repo = DatasetRepository(session)
        await repo.persist_factory_result(
            tenant_id="tenant-1", env="sim", dataset_name="refund-sft",
            dataset_type="sft", version=1, manifest_uri=manifest_uri, result=initial)

    changed_governance = await DatasetFactory(evaluator=lambda _sample: "rejected").build(
        tenant_id="tenant-1", env="sim", dataset_name="refund-sft",
        dataset_type="sft", samples=[_raw()])
    changed_hash = await DatasetFactory().build(
        tenant_id="tenant-1", env="sim", dataset_name="refund-sft",
        dataset_type="sft", samples=[_raw(payload={"intent": "different"})])
    async with factory() as conflict:
        repo = DatasetRepository(conflict)
        for conflicting in (changed_governance, changed_hash):
            with pytest.raises(ValueError, match="factory result conflicts"):
                await repo.persist_factory_result(
                    tenant_id="tenant-1", env="sim", dataset_name="refund-sft",
                    dataset_type="sft", version=1, manifest_uri=manifest_uri,
                    result=conflicting)
        with pytest.raises(ValueError, match="factory result scope conflicts"):
            await repo.persist_factory_result(
                tenant_id="tenant-1", env="prod", dataset_name="refund-sft",
                dataset_type="sft", version=1, manifest_uri=manifest_uri, result=initial)
    async with factory() as checked:
        assert await checked.scalar(select(func.count()).select_from(Dataset)) == 1
        assert await checked.scalar(select(func.count()).select_from(DatasetVersion)) == 1
        assert await checked.scalar(select(func.count()).select_from(DatasetSplit)) == 1
        assert await checked.scalar(select(func.count()).select_from(DatasetSample)) == 1


@pytest.mark.asyncio
async def test_factory_registry_exact_replay_preserves_frozen_version_and_rejects_extra_split(
        db_engine):
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    result = await DatasetFactory().build(
        tenant_id="tenant-1", env="sim", dataset_name="refund-sft",
        dataset_type="sft", samples=[_raw()])
    manifest_uri = "datasets/tenant-1/sim/refund-sft/v1/manifest.json"
    async with factory() as initial:
        version = await DatasetRepository(initial).persist_factory_result(
            tenant_id="tenant-1", env="sim", dataset_name="refund-sft",
            dataset_type="sft", version=1, manifest_uri=manifest_uri, result=result)
        version_id = version.id
    async with factory() as lifecycle:
        repo = DatasetRepository(lifecycle)
        await repo.approve_version(
            version_id, approved_by="reviewer-1", reason="reviewed",
            proposal_ref="proposal-3e")
        frozen = await repo.freeze_version(version_id)
        frozen_at = frozen.frozen_at
        await lifecycle.commit()
    async with factory() as replay:
        returned = await DatasetRepository(replay).persist_factory_result(
            tenant_id="tenant-1", env="sim", dataset_name="refund-sft",
            dataset_type="sft", version=1, manifest_uri=manifest_uri, result=result)
        assert (returned.id, returned.status, returned.is_frozen, returned.frozen_at) == (
            version_id, "frozen", True, frozen_at)
    async with factory() as extended:
        extended.add(DatasetSplit(
            dataset_version_id=version_id, tenant_id="tenant-1", env="sim",
            name="eval", sample_count=0, manifest_uri=manifest_uri))
        await extended.commit()
    async with factory() as rejected:
        with pytest.raises(ValueError, match="factory result conflicts"):
            await DatasetRepository(rejected).persist_factory_result(
                tenant_id="tenant-1", env="sim", dataset_name="refund-sft",
                dataset_type="sft", version=1, manifest_uri=manifest_uri, result=result)
    async with factory() as checked:
        version = await checked.get(DatasetVersion, version_id)
        assert (version.status, version.is_frozen, version.frozen_at) == (
            "frozen", True, frozen_at)
        assert await checked.scalar(select(func.count()).select_from(DatasetSample)) == 1


def test_dataset_leakage_checks_ids_hashes_env_and_rsi_visibility():
    train = [_raw(sample_id="train", payload={"x": 1})]
    evaluation = [_raw(sample_id="eval", payload={"x": 2})]
    held_out = [_raw(sample_id="held", payload={"x": 3})]
    assert_no_dataset_leakage(train, evaluation, held_out=held_out, rsi_visible=[])

    with pytest.raises(ValueError, match="sample_id"):
        assert_no_dataset_leakage(train, [_raw(sample_id="train", payload={"x": 9})])
    with pytest.raises(ValueError, match="content_hash"):
        assert_no_dataset_leakage(train, [_raw(sample_id="other", payload={"x": 1})])
    with pytest.raises(ValueError, match="env"):
        assert_no_dataset_leakage(train, [_raw(sample_id="prod", env="prod", payload={"x": 2})])
    with pytest.raises(ValueError, match="held_out"):
        assert_no_dataset_leakage(
            train, evaluation, held_out=held_out, rsi_visible=[held_out[0]])
