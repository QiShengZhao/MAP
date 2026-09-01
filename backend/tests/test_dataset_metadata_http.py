"""HTTP boundary tests for the governed Dataset Registry metadata seam."""
import pytest
from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient

from agent.intelligence.dataset.metadata import (
    DatasetMetadataDiff,
    DatasetMetadataExport,
    DatasetMetadataService,
    DatasetMetadataView,
)
from agent.intelligence.dataset.metadata_access import (
    DatasetMetadataAccessAuditAck,
    DatasetMetadataAccessAuthorizationReceipt,
    DatasetMetadataAccessService,
)
from app.api.deps import AuthContext, get_auth
from app.api.routes_dataset_metadata import (
    get_dataset_metadata_access_service,
    router,
)


TENANT = "tenant-http"
ENV = "sim"
ACTOR = "reviewer-http"
WHEN = "2026-08-27T00:00:00+00:00"


def _app(access, *, auth=None):
    app = FastAPI()
    app.include_router(router)
    app.dependency_overrides[get_auth] = lambda: auth or AuthContext(
        user_id=ACTOR, tenant_id=TENANT, role="admin")
    app.dependency_overrides[get_dataset_metadata_access_service] = lambda: access
    return app


def _access(*, audit_sink=None, authorizer=None,
            approval_ref="approval-http"):
    metadata = DatasetMetadataService(object())
    view = DatasetMetadataView(
        schema_version="dataset-metadata.v1", tenant_id=TENANT, env=ENV,
        dataset_id="dataset-http", dataset={
            "name": "safe", "secret_ref": "[REDACTED]",
        },
        version={"version": 1, "is_frozen": True}, splits=(), samples=())
    diff = DatasetMetadataDiff(
        schema_version="dataset-metadata.v1", tenant_id=TENANT, env=ENV,
        dataset_id="dataset-http", from_version=1, to_version=2,
        summary={"manifest": {"changed": False}})
    exported = DatasetMetadataExport(
        schema_version="dataset-metadata.v1", tenant_id=TENANT, env=ENV,
        dataset_id="dataset-http", version=1,
        manifest=view.as_dict(), checksum_algorithm="sha256", checksum="a" * 64)

    async def read(**_kwargs):
        return view

    async def metadata_diff(**_kwargs):
        return diff

    async def export(**_kwargs):
        return exported

    metadata.read = read
    metadata.diff = metadata_diff
    metadata.export = export

    async def authorize(request):
        return DatasetMetadataAccessAuthorizationReceipt(
            request_id=request.request_id, tenant_id=request.tenant_id,
            env=request.env, actor_id=request.actor_id,
            dataset_id=request.dataset_id, operation=request.operation,
            version=request.version, from_version=request.from_version,
            to_version=request.to_version, allowed=True,
            role="dataset_reviewer", authority="3j-policy",
            authority_version="v1", authorized_at=WHEN,
            approval_ref=(approval_ref if request.operation == "export" else None))

    async def audit(event):
        return DatasetMetadataAccessAuditAck(
            request_id=event.request_id, tenant_id=event.tenant_id,
            env=event.env, actor_id=event.actor_id, dataset_id=event.dataset_id,
            operation=event.operation, version=event.version,
            from_version=event.from_version, to_version=event.to_version,
            recorded=True, audit_ref="audit-http", recorded_at=WHEN)

    return DatasetMetadataAccessService(
        metadata, authorizer=authorize if authorizer is None else authorizer,
        audit_sink=audit if audit_sink is None else audit_sink)


async def _request(app, method, path, **kwargs):
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        return await client.request(method, path, **kwargs)


@pytest.mark.parametrize(
    ("method", "path", "body", "field"),
    [
        ("POST", "/v1/dataset-metadata/read",
         {"tenant_id": TENANT, "env": ENV, "request_id": "http-read",
          "dataset_id": "dataset-http", "version": 1}, "dataset_id"),
        ("POST", "/v1/dataset-metadata/diff",
         {"tenant_id": TENANT, "env": ENV, "request_id": "http-diff",
          "dataset_id": "dataset-http", "from_version": 1, "to_version": 2},
         "dataset_id"),
        ("POST", "/v1/dataset-metadata/export",
         {"tenant_id": TENANT, "env": ENV, "request_id": "http-export",
          "dataset_id": "dataset-http", "version": 1,
          "approval_ref": "approval-http"}, "checksum"),
    ],
)
async def test_http_metadata_operations_use_injected_authority_and_safe_result(
        method, path, body, field):
    response = await _request(_app(_access()), method, path, json=body)
    assert response.status_code == 200
    payload = response.json()
    assert field in payload
    if "dataset" in payload:
        assert payload["dataset"]["secret_ref"] == "[REDACTED]"
    elif "manifest" in payload:
        assert payload["manifest"]["dataset"]["secret_ref"] == "[REDACTED]"
    assert "payload" not in response.text
    assert "prompt" not in response.text


async def test_http_metadata_binds_tenant_and_actor_to_auth():
    response = await _request(
        _app(_access()), "POST", "/v1/dataset-metadata/read",
        json={"tenant_id": "tenant-other", "env": ENV, "request_id": "cross",
              "dataset_id": "dataset-http", "version": 1})
    assert response.status_code == 403
    assert "tenant-other" not in response.text


async def test_http_export_requires_approval_reference():
    response = await _request(
        _app(_access()), "POST", "/v1/dataset-metadata/export",
        json={"tenant_id": TENANT, "env": ENV, "request_id": "no-approval",
              "dataset_id": "dataset-http", "version": 1})
    assert response.status_code in {403, 422}
    assert "approval" in response.text.lower()


async def test_http_strict_body_does_not_echo_secret_or_payload():
    response = await _request(
        _app(_access()), "POST", "/v1/dataset-metadata/read",
        json={"tenant_id": TENANT, "env": ENV, "request_id": "strict",
              "dataset_id": "dataset-http", "version": 1,
              "payload": "raw-sample-token", "secret": "do-not-echo"})
    assert response.status_code == 422
    assert "raw-sample-token" not in response.text
    assert "do-not-echo" not in response.text


async def test_http_audit_failure_never_releases_metadata():
    async def failed_audit(_event):
        raise RuntimeError("token=must-not-leak")

    response = await _request(
        _app(_access(audit_sink=failed_audit)), "POST",
        "/v1/dataset-metadata/read",
        json={"tenant_id": TENANT, "env": ENV, "request_id": "audit-fail",
              "dataset_id": "dataset-http", "version": 1})
    assert response.status_code == 503
    assert "safe" not in response.text
    assert "must-not-leak" not in response.text


async def test_http_authorizer_failure_is_unavailable_not_denied():
    async def failed_authorizer(_request):
        raise RuntimeError("token=must-not-leak")

    response = await _request(
        _app(_access(authorizer=failed_authorizer)), "POST",
        "/v1/dataset-metadata/read",
        json={"tenant_id": TENANT, "env": ENV, "request_id": "auth-fail",
              "dataset_id": "dataset-http", "version": 1})
    assert response.status_code == 503
    assert "safe" not in response.text
    assert "must-not-leak" not in response.text


async def test_http_missing_authority_is_explicitly_unavailable():
    metadata = DatasetMetadataService(object())
    access = DatasetMetadataAccessService(metadata, authorizer=None, audit_sink=None)
    response = await _request(
        _app(access), "POST", "/v1/dataset-metadata/read",
        json={"tenant_id": TENANT, "env": ENV, "request_id": "missing",
              "dataset_id": "dataset-http", "version": 1})
    assert response.status_code == 501
