"""ERP request sessions stay on Commerce-owned DB and authenticated RLS scope."""
import httpx
import pytest


@pytest.mark.asyncio
async def test_erp_internal_rpc_grants_service_scope_only_after_token_check(
        client, monkeypatch):
    from thor.core.config import settings
    from MAPstore.core import database as commerce_database
    from MAPstore.services.shop_erp.main import app as erp_app

    monkeypatch.setattr(settings, "INTERNAL_TOKEN", "erp-test-token")
    grants = []

    async def record_service_scope(_session):
        grants.append(True)

    monkeypatch.setattr(commerce_database, "set_service_context",
                        record_service_scope)
    async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=erp_app),
            base_url="http://shop-erp") as erp_client:
        path = "/internal/erp/customers/member-tier"
        params = {"tenant_id": "tenant-test", "user_id": "user-test"}
        denied = await erp_client.get(
            path, params=params, headers={"X-Internal-Token": "wrong"})
        assert denied.status_code == 403
        assert not grants

        allowed = await erp_client.get(
            path, params=params,
            headers={"X-Internal-Token": "erp-test-token"})
        assert allowed.status_code == 200, allowed.text
        assert grants == [True]
