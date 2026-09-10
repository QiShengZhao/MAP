"""3G1 pre-job adapters backed by the 3E Dataset Registry/Factory."""

from datetime import datetime, timezone

import pytest
from sqlalchemy import func, select

from agent.intelligence.continuous.training import (
    ApprovalEvidence,
    ContinuousTrainingService,
    TriggerEvent,
)
from agent.intelligence.continuous.training_adapters import (
    ContinuousDatasetAdapterError,
    DatasetRegistryTrainingAdapters,
)
from agent.intelligence.dataset.factory import RawSample
from agent.intelligence.dataset.parquet import (
    GovernedParquetPublisher,
    ParquetAuthorizationReceipt,
    SampleContentResolver,
)
from agent.intelligence.dataset.publication import (
    DatasetBuildPublicationReceipt, DatasetBuildPublicationService,
)
from app.domain.dataset_models import Dataset, DatasetSample, DatasetSplit, DatasetVersion
from agent.intelligence.dataset.factory import DatasetRepository, DatasetFrozenError


pytestmark = pytest.mark.asyncio
BASE = datetime(2026, 8, 24, 12, 0, tzinfo=timezone.utc)
TENANT = "tenant-3g1"


class _PublicationStore:
    def __init__(self):
        self.puts = []
        self.objects = {}

    async def put(self, key, body, *, mime, bucket):
        self.puts.append((bucket, key, body, mime))
        self.objects[(bucket, key)] = body

    async def get(self, key, *, bucket):
        return self.objects[(bucket, key)]


class _PublicationResolver(SampleContentResolver):
    async def resolve(self, sample, *, tenant_id, env):
        return {"input": sample.sample_id}


def _publication_authority(session):
    store = _PublicationStore()

    def authorize(request):
        return ParquetAuthorizationReceipt(
            request_id=request.request_id, tenant_id=request.tenant_id,
            env=request.env, dataset_id=request.dataset_id,
            version=request.version, actor_id=request.actor_id,
            object_key=request.object_key, row_count=request.row_count,
            content_hash=request.content_hash, operation=request.operation,
            allowed=True, authority="continuous-training-test",
            authority_version="v1", authorized_at=BASE.isoformat())

    publisher = GovernedParquetPublisher(
        session, storage=store, bucket="map-datasets", bucket_ensurer=lambda _bucket: None,
        authorizer=authorize, content_resolver=_PublicationResolver())
    return DatasetBuildPublicationService(session, publisher=publisher, clock=lambda: BASE), store


def _approval(*, tenant=TENANT, env="sim", task_key="refund", task_version=2):
    return ApprovalEvidence(
        tenant_id=tenant, env=env, task_key=task_key, task_version=task_version,
        approved_by="reviewer", role="human_reviewer", granted=True,
        approved_at=BASE, reason="pre-job review", proposal_ref="proposal-3g1")


def _event(**overrides):
    value = dict(
        event_id="window-1", tenant_id=TENANT, env="sim", task_key="refund",
        task_version=2, trigger="scheduled", occurred_at=BASE,
        approval=_approval())
    value.update(overrides)
    return TriggerEvent(**value)


def _sample(sample_id="s-1", *, tenant=TENANT, env="sim", quality=.95,
            consent="own_models"):
    return RawSample(
        sample_id=sample_id, tenant_id=tenant, env=env, source="trajectory",
        consent_scope=consent, payload={"input": sample_id},
        pii_types=(), trajectory_id=f"traj-{sample_id}", quality_score=quality,
        label_source="human", retention="90d")


def _provider(samples=None):
    samples = tuple(samples or (_sample(), _sample("s-2", quality=.9)))

    async def provide(event, **_kwargs):
        return {
            "tenant_id": event.tenant_id, "env": event.env,
            "task_key": event.task_key, "task_version": event.task_version,
            "window_id": "window-2026-08-24",
            "samples": samples,
            "lineage": {"source": "test-window", "window_id": "window-2026-08-24"},
        }
    return provide


async def test_data_window_build_quality_gate_persist_and_freeze_real_registry(db_session):
    publication, store = _publication_authority(db_session)
    adapters = DatasetRegistryTrainingAdapters(
        db_session, tenant_id=TENANT, window_provider=_provider(),
        approval_checker=lambda **_kwargs: True,
        dataset_name="refund", dataset_type="sft", min_quality_score=.8,
        min_samples=1, publication_service=publication)
    event = _event()
    window = await adapters.data_window(event=event, stage="data_window", context={})
    built = await adapters.dataset_build(
        event=event, stage="dataset_build", context={"data_window": window})
    assert built["passed"] is True
    assert built["tenant_id"] == TENANT
    assert built["env"] == "sim"
    assert built["task_version"] == 2
    assert await db_session.scalar(select(func.count()).select_from(Dataset)) == 1
    assert await db_session.scalar(select(func.count()).select_from(DatasetVersion)) == 1
    assert await db_session.scalar(select(func.count()).select_from(DatasetSample)) == 2
    assert await db_session.scalar(select(func.count()).select_from(DatasetSplit)) == 1

    quality = await adapters.quality_gate(
        event=event, stage="quality_gate", context={"data_window": window, "dataset_build": built})
    assert quality["passed"] is True
    version = await db_session.scalar(select(DatasetVersion))
    assert version.is_frozen is True
    assert version.status == "frozen"
    assert version.lineage["task_version"] == 2
    assert quality["publication"]["dataset_version_id"] == version.id
    assert len(store.puts) == 1
    assert version.id not in adapters._factory_results
    assert "input" not in repr(quality)

    with pytest.raises(DatasetFrozenError):
        await DatasetRepository(db_session).update_version(
            version.id, quality_score=.1)


async def test_quality_failure_does_not_freeze_or_create_training_job_artifact(db_session):
    adapters = DatasetRegistryTrainingAdapters(
        db_session, tenant_id=TENANT, window_provider=_provider((_sample(quality=.2),)),
        approval_checker=lambda **_kwargs: True,
        dataset_name="low-quality", dataset_type="sft", min_quality_score=.8,
        min_samples=1)
    event = _event(event_id="low-quality")
    window = await adapters.data_window(event=event, stage="data_window", context={})
    built = await adapters.dataset_build(
        event=event, stage="dataset_build", context={"data_window": window})
    quality = await adapters.quality_gate(
        event=event, stage="quality_gate", context={"data_window": window, "dataset_build": built})
    assert quality["passed"] is False
    assert quality["reason"] in {"no_qualified_samples", "quality_below_threshold"}
    version = await db_session.scalar(select(DatasetVersion))
    assert version.is_frozen is False
    assert version.status == "draft"
    assert "job_id" not in quality


async def test_missing_or_forged_publication_authority_never_passes_frozen_gate(db_session):
    adapters = DatasetRegistryTrainingAdapters(
        db_session, tenant_id=TENANT, window_provider=_provider(),
        approval_checker=lambda **_kwargs: True, dataset_name="missing-publication",
        dataset_type="sft", min_quality_score=.8, min_samples=1)
    event = _event(event_id="missing-publication")
    window = await adapters.data_window(event=event, context={})
    built = await adapters.dataset_build(event=event, context={"data_window": window})
    missing = await adapters.quality_gate(
        event=event, context={"data_window": window, "dataset_build": built})
    assert missing["passed"] is False
    assert missing["reason"] == "publication_authority_missing" and missing["retryable"] is True
    version = await db_session.scalar(select(DatasetVersion).where(
        DatasetVersion.id == built["dataset_version_id"]))
    assert version is not None and version.is_frozen is True

    class ForgedPublication:
        async def publish(self, request):
            receipt = DatasetBuildPublicationReceipt(
                request_id=request.request_id, request_fingerprint="a" * 64,
                tenant_id=request.tenant_id, env=request.env, dataset_id=request.dataset_id,
                dataset_version_id=built["dataset_version_id"], version=request.version,
                manifest_hash=request.factory_result.manifest_hash,
                object_bucket="map-datasets",
                object_key=(f"datasets/{request.tenant_id}/{request.env}/{request.dataset_id}/"
                            f"v{request.version}.parquet"),
                content_sha256="b" * 64, row_count=built["sample_count"],
                training_eligible=True, completed=True,
                published_at="2026-08-24T12:00:00+00:00")
            object.__setattr__(receipt, "object_key", "datasets/forged/v99.parquet")
            return receipt

    adapters.publication_service = ForgedPublication()
    forged = await adapters.quality_gate(
        event=event, context={"data_window": window, "dataset_build": built})
    assert forged["passed"] is False
    assert forged["reason"] == "publication_receipt_invalid" and forged["retryable"] is True

    wrong_scope = dict(built, dataset_id="dataset-other")
    with pytest.raises(ContinuousDatasetAdapterError, match="dataset_version_scope"):
        await adapters.quality_gate(
            event=event, context={"data_window": window, "dataset_build": wrong_scope})


async def test_frozen_publication_failure_retries_same_context_until_inventory_succeeds(db_session):
    real_publication, store = _publication_authority(db_session)

    class FailOnce:
        def __init__(self):
            self.calls = 0

        async def publish(self, request):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("storage unavailable")
            return await real_publication.publish(request)

    publication = FailOnce()
    adapters = DatasetRegistryTrainingAdapters(
        db_session, tenant_id=TENANT, window_provider=_provider(),
        approval_checker=lambda **_kwargs: True, dataset_name="retry-publication",
        dataset_type="sft", min_quality_score=.8, min_samples=1,
        publication_service=publication)
    event = _event(event_id="retry-publication")
    window = await adapters.data_window(event=event, context={})
    built = await adapters.dataset_build(event=event, context={"data_window": window})
    context = {"data_window": window, "dataset_build": built}
    failed = await adapters.quality_gate(event=event, context=context)
    succeeded = await adapters.quality_gate(event=event, context=context)
    assert failed["passed"] is False and failed["reason"] == "publication_failed"
    assert succeeded["passed"] is True and publication.calls == 2
    assert len(store.puts) == 1


async def test_window_scope_consent_and_version_are_fail_closed(db_session):
    adapters = DatasetRegistryTrainingAdapters(
        db_session, tenant_id=TENANT, window_provider=_provider((_sample(consent="none"),)),
        approval_checker=lambda **_kwargs: True,
        dataset_name="bad-scope", dataset_type="sft", min_quality_score=0.0,
        min_samples=1)
    with pytest.raises(ContinuousDatasetAdapterError, match="event tenant scope"):
        await adapters.data_window(
            event=_event(tenant_id="tenant-other"), stage="data_window", context={})

    with pytest.raises(ContinuousDatasetAdapterError, match="consent"):
        await adapters.data_window(
            event=_event(event_id="bad-consent"), stage="data_window", context={})


async def test_service_stops_before_training_job_when_registry_quality_rejects(db_session):
    adapters = DatasetRegistryTrainingAdapters(
        db_session, tenant_id=TENANT,
        window_provider=_provider((_sample("low-service", quality=.2),)),
        approval_checker=lambda **_kwargs: True,
        dataset_name="service-quality", dataset_type="sft",
        min_quality_score=.8, min_samples=1)
    later_calls = []
    stages = {
        "data_window": adapters.data_window,
        "dataset_build": adapters.dataset_build,
        "quality_gate": adapters.quality_gate,
        **{stage: (lambda **_kwargs: later_calls.append(stage) or {"passed": True})
           for stage in ("training", "model_eval", "shadow", "canary", "production")},
    }
    service = ContinuousTrainingService(
        adapters=stages, approval_checker=lambda **_kwargs: True,
        enabled=True, weekly_quota=1, clock=lambda: BASE)
    report = await service.run(_event(event_id="service-quality"))
    assert report.status == "quality_rejected"
    assert report.job is None
    assert report.failed_stage == "quality_gate"
    assert later_calls == []


async def _quality_with_checker(db_session, checker, *, approval=None, event_id="approval"):
    adapters = DatasetRegistryTrainingAdapters(
        db_session, tenant_id=TENANT, window_provider=_provider(),
        approval_checker=checker, dataset_name=f"{event_id}-dataset",
        dataset_type="sft", min_quality_score=.8, min_samples=1)
    event = _event(event_id=event_id, approval=approval or _approval())
    window = await adapters.data_window(event=event, stage="data_window", context={})
    built = await adapters.dataset_build(
        event=event, stage="dataset_build", context={"data_window": window})
    quality = await adapters.quality_gate(
        event=event, stage="quality_gate", context={"data_window": window, "dataset_build": built})
    version = await db_session.scalar(select(DatasetVersion).where(
        DatasetVersion.id == built["dataset_version_id"]))
    return quality, version


async def test_approval_checker_denial_leaves_dataset_version_draft(db_session):
    quality, version = await _quality_with_checker(
        db_session, lambda **_kwargs: False, event_id="approval-denied")
    assert quality == {
        "passed": False, "reason": "approval_not_authorized",
        "dataset_version_id": version.id,
    }
    assert version.status == "draft" and version.is_frozen is False
    assert version.approved_by == "" and version.approved_at is None


async def test_granted_false_evidence_cannot_freeze_dataset_version(db_session):
    approval = _approval()
    object.__setattr__(approval, "granted", False)
    quality, version = await _quality_with_checker(
        db_session, lambda **_kwargs: True, approval=approval,
        event_id="approval-granted-false")
    assert quality["passed"] is False
    assert quality["reason"] == "approval_not_granted"
    assert version.status == "draft" and version.is_frozen is False
    assert version.approved_by == "" and version.approved_at is None


async def test_approval_checker_exception_leaves_dataset_version_draft(db_session):
    def broken_checker(**_kwargs):
        raise RuntimeError("approval backend unavailable")

    quality, version = await _quality_with_checker(
        db_session, broken_checker, event_id="approval-error")
    assert quality["passed"] is False
    assert quality["reason"] == "approval_authority_failed"
    assert version.status == "draft" and version.is_frozen is False
    assert version.approved_by == "" and version.approved_at is None
