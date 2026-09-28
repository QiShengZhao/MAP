import httpx


async def test_shop_and_identity_management_reach_commerce_owners(monkeypatch):
    from MAPstore.gateway.app import app
    for name in ("IDENTITY", "CATALOG", "ORDER", "ERP"):
        monkeypatch.setenv(f"COMMERCE_{name}_URL", f"http://{name.lower()}")
    monkeypatch.setenv("COMMERCE_INTERNAL_TOKEN", "owner-credential")
    monkeypatch.setenv("COMMERCE_PLATFORM_TENANT_ID", "self-store")
    seen = []

    def upstream(request):
        seen.append(request)
        if request.url.path == "/v1/auth/validate":
            return httpx.Response(200, json={"user_id":"manager", "tenant_id":"self-store",
                "commerce_admin":True, "account_type":"platform_manager", "actor_kind":"user"})
        return httpx.Response(200, json={"ok":True})

    async with httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as owner:
        app.state.upstream_client = owner
        try:
            async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://gateway") as client:
                for path, method, host, expected in (
                    ("/v1/platform/shops", "GET", "catalog", "/internal/platform-admin/shops"),
                    ("/v1/platform/shops/merchant/approve", "POST", "catalog", "/internal/platform-admin/shops/merchant/approve"),
                    ("/v1/platform/tenants", "GET", "identity", "/v1/platform/tenants"),
                    ("/v1/platform/self-operated-stores", "POST", "identity", "/v1/platform/self-operated-stores"),
                ):
                    result = await client.request(method, path, headers={"authorization":"Bearer manager-token",
                         "x-service-identity":"spoofed", "x-internal-token":"spoofed"})
                    assert result.status_code == 200, path
                    assert seen[-1].url.host == host and seen[-1].url.path == expected
                    assert "x-service-identity" not in seen[-1].headers
                    if host == "identity":
                        assert "x-internal-token" not in seen[-1].headers
                    else:
                        assert seen[-1].headers["x-internal-token"] == "owner-credential"
        finally:
            del app.state.upstream_client
