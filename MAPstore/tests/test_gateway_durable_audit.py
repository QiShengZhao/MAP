"""Public audit aggregation must use owner-local, tenant-scoped durable facts."""
import httpx
import pytest


@pytest.fixture
def gateway_audit_env(monkeypatch):
    from MAPstore.gateway.app import app
    for name in ("IDENTITY", "CATALOG", "ORDER", "ERP"):
        monkeypatch.setenv(f"COMMERCE_{name}_URL", f"http://{name.lower()}")
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "audit-owner-key")
    monkeypatch.setenv("COMMERCE_PLATFORM_TENANT_ID", "self-store")
    return app


def manager_response():
    return httpx.Response(200, json={"user_id": "manager", "tenant_id": "self-store",
        "commerce_admin": True, "account_type": "platform_manager", "actor_kind": "user"})


async def test_durable_audit_aggregates_only_authorized_scoped_owner_dtos(gateway_audit_env):
    app = gateway_audit_env
    seen = []

    def upstream(request):
        seen.append(request)
        if request.url.path == "/v1/auth/validate":
            return manager_response()
        assert request.url.path == "/internal/management-audits"
        assert request.url.params["tenant_id"] == "merchant-1"
        assert request.headers["x-internal-token"] == "audit-owner-key"
        assert "x-platform-admin-id" not in request.headers
        owner = request.url.host
        return httpx.Response(200, json={"owner": owner, "tenant_id": "merchant-1", "events": [{
            "id": owner + "-event", "tenant_id": "merchant-1", "target_owner": owner,
            "actor_id": "manager", "actor_kind": "user", "method": "PUT",
            "action": "moderate_review", "request_id": "audit-1", "operations": [],
            "created_at": "2026-09-28T12:00:00" if owner == "order" else "2026-09-28T11:00:00"}]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as owner:
        app.state.upstream_client = owner
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gateway") as client:
                response = await client.get("/v1/platform/audit?tenant_id=merchant-1&limit=1",
                    headers={"authorization": "Bearer manager", "x-platform-admin-id": "spoof"})
                assert response.status_code == 200, response.text
                assert [event["id"] for event in response.json()["events"]] == ["order-event"]
                assert {request.url.host for request in seen if request.url.path == "/internal/management-audits"} == {"catalog", "order"}
        finally:
            del app.state.upstream_client


@pytest.mark.parametrize("query", ["", "?limit=201&tenant_id=merchant", "?tenant_id=a&tenant_id=b",
                                  "?tenant_id=merchant&limit=%C2%B2", "?tenant_id=merchant&limit=999999999999999999999"])
async def test_audit_requires_one_explicit_tenant_and_bounded_limit(gateway_audit_env, query):
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=gateway_audit_env), base_url="http://gateway") as client:
        response = await client.get("/v1/platform/audit" + query, headers={"authorization": "Bearer manager"})
    assert response.status_code == 422


@pytest.mark.parametrize("failure", ["unavailable", "wrong-tenant"])
async def test_audit_owner_failure_never_turns_into_an_empty_success(gateway_audit_env, failure):
    app = gateway_audit_env

    def upstream(request):
        if request.url.path == "/v1/auth/validate":
            return manager_response()
        if request.url.host == "order" and failure == "unavailable":
            return httpx.Response(503)
        return httpx.Response(200, json={"owner": request.url.host,
            "tenant_id": "other" if failure == "wrong-tenant" else "merchant", "events": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as owner:
        app.state.upstream_client = owner
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gateway") as client:
                response = await client.get("/v1/platform/audit?tenant_id=merchant", headers={"authorization": "Bearer manager"})
                assert response.status_code == 503
        finally:
            del app.state.upstream_client
