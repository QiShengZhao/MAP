"""Commerce's public gateway must not depend on Thor's process or code."""

from pathlib import Path

import httpx
import pytest
import yaml


@pytest.mark.asyncio
async def test_commerce_gateway_routes_and_preserves_http_contract(monkeypatch):
    from MAPstore.gateway.app import app

    for name in ("IDENTITY", "CATALOG", "ORDER", "SUPPORT", "ERP"):
        monkeypatch.setenv(f"COMMERCE_{name}_URL", f"http://{name.lower()}:8000")
    seen = []

    async def upstream(request):
        seen.append(request)
        return httpx.Response(
            201, content=b'{"ok":true}',
            headers=[("content-type", "application/json"),
                     ("set-cookie", "sid=a; HttpOnly"),
                     ("set-cookie", "csrf=b; SameSite=Lax")],
        )

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as upstream_client:
        app.state.upstream_client = upstream_client
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                          base_url="http://gateway") as client:
                cases = [
                    ("GET", "/store/products?tag=a&tag=b", "catalog"),
                    ("GET", "/robots.txt", "catalog"),
                    ("GET", "/product/p1", "catalog"),
                    ("GET", "/v1/shop/products/p1", "catalog"),
                    ("POST", "/v1/shop/orders", "order"),
                    ("POST", "/v1/shop/contact", "support"),
                    ("GET", "/v1/support/tickets", "support"),
                    ("GET", "/v1/erp/catalog/model", "catalog"),
                    ("PATCH", "/v1/erp/orders/o1", "erp"),
                    ("GET", "/erp/orders", "erp"),
                    ("GET", "/v1/merchant/profile", "erp"),
                    ("GET", "/v1/platform/storefront", "catalog"),
                    ("POST", "/v1/auth/login", "identity"),
                ]
                for method, path, host in cases:
                    response = await client.request(
                        method, path, content=b"request-body" if method != "GET" else None,
                        headers={"authorization": "Bearer commerce", "x-request-id": "trace-1",
                                 "x-forwarded-for": "203.0.113.66",
                                 "x-forwarded-proto": "https",
                                 "x-real-ip": "203.0.113.66"},
                    )
                    assert response.status_code == 201, path
                    assert response.content == b'{"ok":true}'
                    assert len(response.headers.get_list("set-cookie")) == 2
                    sent = seen[-1]
                    assert sent.url.host == host, path
                    assert sent.url.raw_path.decode() == path, path
                    assert sent.headers["authorization"] == "Bearer commerce"
                    assert sent.headers["x-request-id"] == "trace-1"
                    assert "x-forwarded-for" not in sent.headers
                    assert "x-forwarded-proto" not in sent.headers
                    assert "x-real-ip" not in sent.headers
                    if method != "GET":
                        assert sent.content == b"request-body"
        finally:
            del app.state.upstream_client


@pytest.mark.asyncio
async def test_platform_management_requires_live_commerce_manager_and_internal_boundary(monkeypatch):
    from MAPstore.gateway.app import app

    monkeypatch.setenv("COMMERCE_IDENTITY_URL", "http://identity:8000")
    monkeypatch.setenv("COMMERCE_CATALOG_URL", "http://catalog:8000")
    monkeypatch.setenv("COMMERCE_ORDER_URL", "http://order:8000")
    monkeypatch.setenv("COMMERCE_ERP_URL", "http://erp:8000")
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "gateway-secret")
    monkeypatch.setenv("COMMERCE_PLATFORM_TENANT_ID", "platform-t1")
    seen = []
    manager = True

    async def upstream(request):
        seen.append(request)
        if request.url.host == "identity":
            return httpx.Response(200, json={
                "user_id": "u1", "tenant_id": "t1", "role": "owner",
                "account_type": "platform_manager" if manager else "merchant",
                "commerce_admin": manager, "actor_kind": "user",
            })
        return httpx.Response(207, content=b'{"owner":true}',
                              headers={"content-type": "application/json"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as proxy_client:
        app.state.upstream_client = proxy_client
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://gateway") as client:
                denied = await client.post("/v1/platform/categories", content=b"raw")
                assert denied.status_code == 401
                assert not seen
                result = await client.post(
                    "/v1/platform/categories?mode=bulk", content=b"raw",
                    headers={"authorization": "Bearer commerce-token",
                             "x-internal-token": "spoofed",
                             "x-platform-tenant-id": "spoofed"})
                assert result.status_code == 207
                assert result.content == b'{"owner":true}'
                assert seen[-2].url.path == "/v1/auth/validate"
                assert seen[-1].url.host == "catalog"
                assert seen[-1].url.path == "/internal/platform-admin/categories"
                assert seen[-1].url.query == b"mode=bulk"
                assert seen[-1].content == b"raw"
                assert seen[-1].headers["x-internal-token"] == "gateway-secret"
                assert seen[-1].headers["x-platform-tenant-id"] == "platform-t1"
                assert (await client.get("/v1/platform/orders", headers={
                    "authorization": "Bearer commerce-token"})).status_code == 207
                assert seen[-1].url.host == "order"
                assert (await client.get("/v1/platform/automation/runs", headers={
                    "authorization": "Bearer commerce-token"})).status_code == 207
                assert seen[-1].url.host == "catalog"
                assert (await client.get("/v1/platform/ops/outbox/dead", headers={
                    "authorization": "Bearer commerce-token"})).status_code == 207
                assert seen[-1].url.host == "erp"
                for path, method in [
                    ("/v1/platform/products", "POST"),
                    ("/v1/platform/products/p1", "PUT"),
                    ("/v1/platform/purchase-orders", "GET"),
                    ("/v1/platform/coupons", "GET"),
                    ("/v1/platform/orders/o1/ship", "POST"),
                ]:
                    before_forbidden = len(seen)
                    response = await client.request(method, path, headers={
                        "authorization": "Bearer commerce-token"})
                    assert response.status_code == 403, path
                    assert len(seen) == before_forbidden + 1, path
                    assert seen[-1].url.host == "identity"
                before = len(seen)
                assert (await client.get("/v1/platform/runs", headers={
                    "authorization": "Bearer commerce-token"})).status_code == 404
                assert len(seen) == before
                manager = False
                assert (await client.get("/v1/platform/products", headers={
                    "authorization": "Bearer commerce-token"})).status_code == 403
                assert seen[-1].url.host == "identity"
        finally:
            del app.state.upstream_client


@pytest.mark.asyncio
async def test_platform_management_fails_closed_without_internal_credential(monkeypatch):
    from MAPstore.gateway.app import app

    monkeypatch.delenv("COMMERCE_INTERNAL_TOKEN", raising=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                  base_url="http://gateway") as client:
        response = await client.get("/v1/platform/products", headers={
            "authorization": "Bearer commerce-token"})
        assert response.status_code == 503


@pytest.mark.asyncio
async def test_legacy_identity_without_manager_validate_contract_cannot_reach_owner(
        monkeypatch):
    from MAPstore.gateway.app import app

    monkeypatch.setenv("COMMERCE_IDENTITY_URL", "http://legacy-identity:8000")
    monkeypatch.setenv("COMMERCE_CATALOG_URL", "http://catalog:8000")
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "gateway-secret")
    monkeypatch.setenv("COMMERCE_PLATFORM_TENANT_ID", "platform-t1")
    seen = []

    async def upstream(request):
        seen.append(request.url.host)
        return httpx.Response(404, json={"detail": "not found"})

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as proxy_client:
        app.state.upstream_client = proxy_client
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://gateway") as client:
                response = await client.get("/v1/platform/categories", headers={
                    "authorization": "Bearer legacy-token"})
                assert response.status_code == 503
                assert seen == ["legacy-identity"]
        finally:
            del app.state.upstream_client


@pytest.mark.parametrize("attack_path", [
    "/v1/platform/payment-channels/%2e%2e/%2e%2e/orders/payment/confirm",
    "/v1/platform/payment-channels/%252e%252e/%252e%252e/orders/payment/confirm",
])
@pytest.mark.asyncio
async def test_manager_path_cannot_escape_platform_admin_prefix(
        monkeypatch, attack_path):
    from MAPstore.gateway.app import app

    monkeypatch.setenv("COMMERCE_IDENTITY_URL", "http://identity:8000")
    monkeypatch.setenv("COMMERCE_ORDER_URL", "http://order:8000")
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "gateway-secret")
    monkeypatch.setenv("COMMERCE_PLATFORM_TENANT_ID", "platform-t1")
    seen = []

    async def upstream(request):
        seen.append(request)
        if request.url.host == "identity":
            return httpx.Response(200, json={
                "tenant_id": "platform-t1", "commerce_admin": True,
                "account_type": "platform_manager", "actor_kind": "user"})
        return httpx.Response(200, json={"found": True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as proxy_client:
        app.state.upstream_client = proxy_client
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://gateway") as client:
                response = await client.post(
                    attack_path,
                    json={"order_no": "victim", "payment_ref": "forged"},
                    headers={"authorization": "Bearer manager"})
                assert response.status_code == 404
                assert all(request.url.host != "order" for request in seen)
        finally:
            del app.state.upstream_client


@pytest.mark.asyncio
async def test_signed_payout_callback_reaches_order_without_human_session(monkeypatch):
    from MAPstore.gateway.app import app

    monkeypatch.setenv("COMMERCE_ORDER_URL", "http://order:8000")
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "gateway-secret")
    seen = []

    async def owner(request):
        seen.append(request)
        return httpx.Response(202, text="accepted")

    async with httpx.AsyncClient(transport=httpx.MockTransport(owner)) as proxy_client:
        app.state.upstream_client = proxy_client
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://gateway") as client:
                response = await client.post(
                    "/v1/platform/payouts/webhook", content=b'{ "exact" : 1 }',
                    headers={"stripe-signature": "signed", "x-payout-provider": "stripe",
                             "x-internal-token": "spoofed", "x-forwarded-for": "spoofed"})
                assert response.status_code == 202
                assert len(seen) == 1
                sent = seen[0]
                assert sent.url.host == "order"
                assert sent.url.path == "/internal/platform-admin/payouts/webhook"
                assert sent.content == b'{ "exact" : 1 }'
                assert sent.headers["stripe-signature"] == "signed"
                assert sent.headers["x-internal-token"] == "gateway-secret"
                assert "x-forwarded-for" not in sent.headers
        finally:
            del app.state.upstream_client


@pytest.mark.asyncio
async def test_platform_outbox_ops_scope_cannot_be_spoofed(monkeypatch):
    from MAPstore.gateway.app import app

    monkeypatch.setenv("COMMERCE_IDENTITY_URL", "http://identity:8000")
    monkeypatch.setenv("COMMERCE_ERP_URL", "http://erp:8000")
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "gateway-secret")
    monkeypatch.setenv("COMMERCE_PLATFORM_TENANT_ID", "platform-t1")
    seen = []

    async def upstream(request):
        seen.append(request)
        if request.url.host == "identity":
            return httpx.Response(200, json={
                "tenant_id": "selected-merchant", "commerce_admin": True,
                "account_type": "platform_manager", "actor_kind": "user"})
        return httpx.Response(200, json={"events": []})

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as proxy_client:
        app.state.upstream_client = proxy_client
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://gateway") as client:
                auth = {"authorization": "Bearer commerce-token"}
                response = await client.get(
                    "/v1/platform/ops/outbox/dead?tenant_id=other&limit=3",
                    headers=auth)
                assert response.status_code == 200
                assert seen[-1].url.path == "/internal/erp/events/dead"
                assert dict(seen[-1].url.params) == {
                    "tenant_id": "platform-t1", "limit": "3"}
                response = await client.post(
                    "/v1/platform/ops/outbox/e1/replay", headers=auth,
                    json={"tenant_id": "other"})
                assert response.status_code == 200
                assert seen[-1].url.path == "/internal/erp/events/dead/e1/replay"
                assert seen[-1].headers["x-internal-token"] == "gateway-secret"
                assert seen[-1].read() == b'{"tenant_id":"platform-t1"}'
        finally:
            del app.state.upstream_client


@pytest.mark.asyncio
async def test_platform_business_audit_reads_reach_durable_catalog_and_order_owners(monkeypatch):
    from MAPstore.gateway.app import app

    monkeypatch.setenv("COMMERCE_IDENTITY_URL", "http://identity:8000")
    monkeypatch.setenv("COMMERCE_ERP_URL", "http://erp:8000")
    monkeypatch.setenv("COMMERCE_CATALOG_URL", "http://catalog:8000")
    monkeypatch.setenv("COMMERCE_ORDER_URL", "http://order:8000")
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "gateway-secret")
    monkeypatch.setenv("COMMERCE_PLATFORM_TENANT_ID", "platform-t1")
    seen = []

    async def upstream(request):
        seen.append(request)
        if request.url.host == "identity":
            return httpx.Response(200, json={
                "tenant_id": "platform-t1", "commerce_admin": True,
                "account_type": "platform_manager", "actor_kind": "user"})
        events = [
            {"action": "platform_review.moderated", "entity_type": "product_review",
             "entity_id": "r1"},
            {"action": "content.approved", "entity_type": "shop_blog_post",
             "entity_id": "p1"},
            {"action": "platform_after_sales.returns.approve",
             "entity_type": "return_request", "entity_id": "x1"},
        ]
        position = {"/internal/platform-admin/reviews/audit": 0,
                    "/internal/platform-admin/content-governance/audit": 1,
                    "/internal/platform-admin/after-sales/audit": 2}[request.url.path]
        return httpx.Response(200, json={"events": [events[position]]})

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as proxy_client:
        app.state.upstream_client = proxy_client
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                         base_url="http://gateway") as client:
                auth = {"authorization": "Bearer commerce-token"}
                cases = [
                    ("/v1/platform/reviews/audit?review_id=r1", "r1"),
                    ("/v1/platform/content-governance/audit?post_id=p1", "p1"),
                    ("/v1/platform/after-sales/audit", "x1"),
                ]
                for path, expected in cases:
                    response = await client.get(path, headers=auth)
                    assert response.status_code == 200, path
                    assert [event["entity_id"] for event in response.json()["events"]] == [expected]
                    suffix = path.split("?")[0].removeprefix("/v1/platform")
                    assert seen[-1].url.path == "/internal/platform-admin" + suffix
                    assert seen[-1].url.host == ("order" if "after-sales" in path else "catalog")
                    assert seen[-1].url.params["tenant_id"] == "platform-t1"
        finally:
            del app.state.upstream_client


@pytest.mark.asyncio
async def test_commerce_gateway_fails_closed_on_unconfigured_and_private_routes(monkeypatch):
    from MAPstore.gateway.app import app

    for name in ("IDENTITY", "CATALOG", "ORDER", "SUPPORT", "ERP"):
        monkeypatch.delenv(f"COMMERCE_{name}_URL", raising=False)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                  base_url="http://gateway") as client:
        assert (await client.get("/v1/auth/login")).status_code == 503
        assert (await client.get("/v1/shop/products")).status_code == 503
        assert (await client.get("/internal/secrets")).status_code == 404
        assert (await client.get("/v1/platform/runs")).status_code == 404
        assert (await client.get("/v1/shopkeeper/private")).status_code == 404
        assert (await client.get("/docs")).status_code == 404
        assert (await client.get("/openapi.json")).status_code == 404
        assert (await client.get("/healthz")).status_code == 200
        assert (await client.get("/readyz")).status_code == 503
        monkeypatch.setenv("COMMERCE_IDENTITY_URL", "file:///etc/passwd")
        assert (await client.get("/v1/auth/login")).status_code == 503
        monkeypatch.setenv("COMMERCE_IDENTITY_URL", "http://identity:invalid")
        assert (await client.get("/v1/auth/login")).status_code == 503


@pytest.mark.asyncio
async def test_commerce_gateway_returns_503_when_upstream_is_down(monkeypatch):
    from MAPstore.gateway.app import app

    monkeypatch.setenv("COMMERCE_CATALOG_URL", "http://catalog:8000")

    async def unavailable(request):
        raise httpx.ConnectError("offline", request=request)

    async with httpx.AsyncClient(transport=httpx.MockTransport(unavailable)) as upstream:
        app.state.upstream_client = upstream
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                          base_url="http://gateway") as client:
                response = await client.get("/v1/shop/products")
                assert response.status_code == 503
                assert "catalog service unavailable" in response.text
        finally:
            del app.state.upstream_client


@pytest.mark.asyncio
async def test_commerce_gateway_readiness_checks_real_upstreams(monkeypatch):
    from MAPstore.gateway.app import app

    for name in ("IDENTITY", "CATALOG", "ORDER", "SUPPORT", "ERP"):
        monkeypatch.setenv(f"COMMERCE_{name}_URL", f"http://{name.lower()}:8000")
    monkeypatch.delenv("COMMERCE_INTERNAL_TOKEN", raising=False)
    monkeypatch.delenv("COMMERCE_PLATFORM_TENANT_ID", raising=False)
    seen = []
    identity_ready = False

    async def upstream(request):
        seen.append(request.url.host)
        return httpx.Response(503 if request.url.host == "identity" and not identity_ready else 200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as upstream_client:
        app.state.upstream_client = upstream_client
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app),
                                          base_url="http://gateway") as client:
                assert (await client.get("/readyz")).status_code == 503
                assert seen == []
                monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "gateway-secret")
                monkeypatch.setenv("COMMERCE_PLATFORM_TENANT_ID", "platform-t1")
                response = await client.get("/readyz")
                assert response.status_code == 503
                assert "identity" in seen
                identity_ready = True
                seen.clear()
                assert (await client.get("/readyz")).status_code == 200
                assert set(seen) == {"identity", "catalog", "order", "support", "erp"}
        finally:
            del app.state.upstream_client


def test_commerce_gateway_image_has_no_thor_source():
    dockerfile = Path(__file__).resolve().parents[1] / "gateway" / "Dockerfile"
    source = dockerfile.read_text()
    assert "COPY MAPstore/gateway /srv/MAPstore/gateway" in source
    assert "COPY thor" not in source
    assert "COPY ." not in source
    assert "thor.platform" not in source


@pytest.mark.parametrize("filename,service_name", [
    ("docker-compose.shop.yml", "api"),
    ("docker-compose.yml", "shop-gateway"),
])
def test_commerce_gateway_is_default_and_has_no_thor_identity_fallback(filename, service_name):
    compose = Path(__file__).resolve().parents[2] / filename
    service = yaml.safe_load(compose.read_text())["services"][service_name]
    assert "profiles" not in service
    assert service["build"]["dockerfile"] == "MAPstore/gateway/Dockerfile"
    assert service["environment"]["COMMERCE_IDENTITY_URL"] == "${COMMERCE_IDENTITY_URL:-http://shop-identity:8000}"
    assert service["depends_on"]["shop-identity"]["condition"] == "service_healthy"
    assert "thor.platform.main" not in str(service)
    assert "thor/Dockerfile" not in str(service)
