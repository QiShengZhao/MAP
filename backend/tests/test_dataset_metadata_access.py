"""3E metadata application access adapter tests (SQLite + injected seams)."""
from datetime import datetime

import pytest

from agent.intelligence.dataset.metadata import DatasetMetadataService
from agent.intelligence.dataset.metadata_access import (
    DatasetMetadataAccessAuditAck,
    DatasetMetadataAccessAuthorizationReceipt,
    DatasetMetadataAccessError,
    DatasetMetadataAccessRequest,
    DatasetMetadataAccessService,
)
from app.domain.dataset_models import Dataset, DatasetVersion, Sample, Split


TENANT = "tenant-1"
ENV = "sim"
ACTOR = "reviewer-1"
WHEN = "2026-08-24T12:00:00+00:00"


async def _seed(db_session):
    dataset = Dataset(tenant_id=TENANT, name="metadata-access", dataset_type="sft",
                      description="scoped", status="approved", policy={"consent": "shared"},
                      retention="90d", created_by=ACTOR)
    db_session.add(dataset)
    await db_session.flush()
    versions = []
    for number in (1, 2):
        version = DatasetVersion(
            dataset_id=dataset.id, tenant_id=TENANT, env=ENV, version=number,
            manifest_uri=f"s3://datasets/{dataset.id}/v{number}.json",
            manifest_hash=f"manifest-{number}", sample_count=1, quality_score=.9,
            status="frozen", is_frozen=True, policy_snapshot={"consent": "shared"},
            lineage={"source": f"lineage-{number}", "accessToken": "not-returned"},
            created_by=ACTOR, approved_by=ACTOR,
            approved_at=datetime(2026, 8, 24), approval_reason="approved",
            proposal_ref=f"proposal-{number}", frozen_at=datetime(2026, 8, 24))
        db_session.add(version)
        await db_session.flush()
        split = Split(dataset_version_id=version.id, tenant_id=TENANT, env=ENV,
                      name="train", sample_count=1,
                      manifest_uri=f"s3://datasets/{dataset.id}/v{number}/train.json")
        db_session.add(split)
        await db_session.flush()
        db_session.add(Sample(
            sample_id=f"sample-{number}", tenant_id=TENANT, source="trajectory",
            consent_scope="shared_models", trajectory_id=f"trajectory-{number}",
            dataset_id=dataset.id, dataset_version_id=version.id, split_id=split.id,
            env=ENV, privacy_class="internal", redaction_version="pii-v1",
            label_source="human", quality_score=.9, created_at=datetime(2026, 8, 24),
            retention="90d", content_uri=f"s3://datasets/secret-{number}.json",
            content_hash=f"hash-{number}", metadata_json={"secret_ref": "vault://hidden"}))
        versions.append(version)
    await db_session.commit()
    return dataset, tuple(versions)


def _request(dataset_id, operation="read", **changes):
    values = dict(request_id=f"metadata-{operation}-request", tenant_id=TENANT, env=ENV,
                  actor_id=ACTOR, dataset_id=dataset_id, operation=operation,
                  version=1, from_version=None, to_version=None)
    if operation == "diff":
        values.update(version=None, from_version=1, to_version=2)
    values.update(changes)
    return DatasetMetadataAccessRequest(**values)


def _receipt(request, **changes):
    values = dict(request_id=request.request_id, tenant_id=request.tenant_id, env=request.env,
                  actor_id=request.actor_id, dataset_id=request.dataset_id,
                  operation=request.operation, version=request.version,
                  from_version=request.from_version, to_version=request.to_version,
                  allowed=True, role="dataset_reviewer", authority="access-policy",
                  authority_version="v1", authorized_at=WHEN,
                  approval_ref=("approval-1" if request.operation == "export" else None))
    values.update(changes)
    return DatasetMetadataAccessAuthorizationReceipt(**values)


def _ack(event, **changes):
    values = dict(request_id=event.request_id, tenant_id=event.tenant_id, env=event.env,
                  actor_id=event.actor_id, dataset_id=event.dataset_id,
                  operation=event.operation, version=event.version,
                  from_version=event.from_version, to_version=event.to_version,
                  recorded=True, audit_ref="audit-record-1", recorded_at=WHEN)
    values.update(changes)
    return DatasetMetadataAccessAuditAck(**values)


def _metadata(db_session):
    # Existing metadata export guard stays in force beneath the new access seam.
    return DatasetMetadataService(
        db_session, export_authorizer=lambda request: request.actor_id == ACTOR)


async def test_read_diff_export_use_real_metadata_service_and_exact_audit_ack(db_session):
    dataset, _versions = await _seed(db_session)
    audited = []

    async def authorize(request):
        return _receipt(request)

    async def audit(event):
        audited.append(event)
        return _ack(event)

    access = DatasetMetadataAccessService(_metadata(db_session), authorizer=authorize,
                                          audit_sink=audit)
    view = await access.read(_request(dataset.id))
    diff = await access.diff(_request(dataset.id, "diff"))
    exported = await access.export(_request(dataset.id, "export"))
    assert view.dataset_id == dataset.id
    assert diff.from_version == 1 and diff.to_version == 2
    assert exported.version == 1 and len(audited) == 3
    assert [event.operation for event in audited] == ["read", "diff", "export"]
    rendered = str((view.as_dict(), diff.as_dict(), exported.as_dict(), audited))
    assert "vault://hidden" not in rendered and "not-returned" not in rendered


@pytest.mark.parametrize("mutation", ["cross_scope", "naive_time", "untrusted_role", "extra_mapping"])
async def test_authorization_receipt_is_exact_scoped_aware_and_secret_free(
        db_session, mutation):
    dataset, _versions = await _seed(db_session)
    request = _request(dataset.id)

    async def authorize(received):
        receipt = _receipt(received)
        if mutation == "cross_scope":
            object.__setattr__(receipt, "tenant_id", "tenant-other")
        elif mutation == "naive_time":
            object.__setattr__(receipt, "authorized_at", "2026-08-24T12:00:00")
        elif mutation == "untrusted_role":
            object.__setattr__(receipt, "role", "untrusted_operator")
        else:
            return {"receipt": receipt, "token": "hidden-token"}
        return receipt

    access = DatasetMetadataAccessService(
        _metadata(db_session), authorizer=authorize, audit_sink=lambda event: _ack(event))
    with pytest.raises(DatasetMetadataAccessError) as raised:
        await access.read(request)
    assert "hidden-token" not in str(raised.value)


async def test_export_requires_approval_ref_safe_role_and_existing_frozen_guard(db_session):
    dataset, _versions = await _seed(db_session)
    request = _request(dataset.id, "export")

    async def missing_approval(received):
        return _receipt(received, approval_ref=None)

    access = DatasetMetadataAccessService(
        _metadata(db_session), authorizer=missing_approval, audit_sink=lambda event: _ack(event))
    with pytest.raises(DatasetMetadataAccessError, match="authorization"):
        await access.export(request)

    draft = DatasetVersion(
        dataset_id=dataset.id, tenant_id=TENANT, env=ENV, version=3,
        manifest_uri=f"s3://datasets/{dataset.id}/v3.json", manifest_hash="manifest-3",
        sample_count=0, quality_score=0, status="draft", is_frozen=False,
        policy_snapshot={}, lineage={}, created_by=ACTOR)
    db_session.add(draft)
    await db_session.commit()
    access = DatasetMetadataAccessService(
        _metadata(db_session), authorizer=lambda received: _receipt(received),
        audit_sink=lambda event: _ack(event))
    with pytest.raises(DatasetMetadataAccessError, match="unavailable"):
        await access.export(_request(dataset.id, "export", version=3))


async def test_invalid_request_bool_authorizer_and_audit_failure_never_release_metadata(db_session):
    dataset, _versions = await _seed(db_session)
    unsafe = _request(dataset.id, request_id="https://user:credential@example.invalid")
    access = DatasetMetadataAccessService(
        _metadata(db_session), authorizer=lambda request: _receipt(request),
        audit_sink=lambda event: _ack(event))
    with pytest.raises(DatasetMetadataAccessError, match="request"):
        await access.read(unsafe)

    request = _request(dataset.id)
    bool_authorizer = DatasetMetadataAccessService(
        _metadata(db_session), authorizer=lambda _request: True,
        audit_sink=lambda event: _ack(event))
    with pytest.raises(DatasetMetadataAccessError, match="authorization"):
        await bool_authorizer.read(request)

    def audit_fails(_event):
        raise RuntimeError("token=do-not-leak")

    failing_audit = DatasetMetadataAccessService(
        _metadata(db_session), authorizer=lambda received: _receipt(received),
        audit_sink=audit_fails)
    with pytest.raises(DatasetMetadataAccessError) as raised:
        await failing_audit.read(request)
    assert "do-not-leak" not in str(raised.value)


async def test_diff_versions_and_audit_ack_are_bound_to_one_exact_scope(db_session):
    dataset, _versions = await _seed(db_session)
    request = _request(dataset.id, "diff")

    async def authorize(received):
        return _receipt(received)

    async def forged_ack(event):
        ack = _ack(event)
        object.__setattr__(ack, "to_version", 99)
        return ack

    access = DatasetMetadataAccessService(_metadata(db_session), authorizer=authorize,
                                          audit_sink=forged_ack)
    with pytest.raises(DatasetMetadataAccessError, match="acknowledgement"):
        await access.diff(request)
    malformed = _request(dataset.id, "diff", from_version=2, to_version=2)
    with pytest.raises(DatasetMetadataAccessError, match="request"):
        await access.diff(malformed)


async def test_mapping_or_extra_shaped_audit_ack_is_not_an_ack(db_session):
    dataset, _versions = await _seed(db_session)

    async def extra_ack(event):
        return {"ack": _ack(event), "token": "hidden-token"}

    access = DatasetMetadataAccessService(
        _metadata(db_session), authorizer=lambda received: _receipt(received),
        audit_sink=extra_ack)
    with pytest.raises(DatasetMetadataAccessError, match="acknowledgement") as raised:
        await access.read(_request(dataset.id))
    assert "hidden-token" not in str(raised.value)
