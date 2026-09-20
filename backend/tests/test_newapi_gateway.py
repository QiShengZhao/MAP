"""new-api 模型网关集成：白名单兜底、配额检查、日志归属解析。"""
from datetime import datetime, timedelta

import pytest

from thor.llm_runtime.model_router import AllProvidersFailed, ModelRouter
from thor.platform_services.newapi import NewApiClient
from thor.platform_services.newapi_sync import tenant_of_log
from thor.platform_services.billing import BillingService


def test_supported_models_includes_defaults():
    assert "gpt-4o" in ModelRouter().supported_models()


@pytest.mark.asyncio
async def test_router_rejects_model_outside_allowlist(monkeypatch):
    from thor.api import deps

    async def fake_allow(tid):
        return ["gpt-4o-mini"]

    monkeypatch.setattr(deps, "get_tenant_allowed_models", fake_allow)
    router = ModelRouter()
    with pytest.raises(AllProvidersFailed):
        await router.chat("gpt-4o", [{"role": "user", "content": "hi"}], None,
                          tenant_id="t1")


@pytest.mark.asyncio
async def test_router_empty_allowlist_does_not_block(monkeypatch):
    from thor.api import deps
    called = {}

    async def fake_allow(tid):
        return []

    async def fake_candidates(model, messages, **_kwargs):
        called["hit"] = True
        return []

    monkeypatch.setattr(deps, "get_tenant_allowed_models", fake_allow)
    router = ModelRouter()
    router.adapters = []   # 避免 fallback 到真实适配器发起网络调用
    monkeypatch.setattr(router, "_candidates", fake_candidates)
    with pytest.raises(AllProvidersFailed):
        # 无适配器时抛 AllProvidersFailed——关键是没有在白名单阶段被拦下
        await router.chat("gpt-4o", [{"role": "user", "content": "hi"}], None,
                          tenant_id="t1")
    assert called.get("hit")


def test_tenant_of_log_parses_token_name():
    item = {"token_name": "MAP-TENANT:9bb091e0-b289-4b4b-b07d-4ecb9fba5f49"}
    assert tenant_of_log(item) == "9bb091e0-b289-4b4b-b07d-4ecb9fba5f49"
    assert tenant_of_log({"token_name": "other"}) is None
    assert tenant_of_log({}) is None


def test_newapi_client_disabled_without_config():
    c = NewApiClient(base_url="", password="")
    assert not c.enabled
    c2 = NewApiClient(base_url="http://new-api:3000", password="x")
    assert c2.enabled


class _FakeAcc:
    def __init__(self, quota=0, used=0, period_end=None):
        self.monthly_token_quota = quota
        self.tokens_used = used
        self.quota_period_end = period_end


@pytest.mark.asyncio
async def test_check_monthly_quota(monkeypatch):
    async def fake_account(db, tid):
        return db

    monkeypatch.setattr(BillingService, "get_account", staticmethod(fake_account))
    # 不限额
    assert await BillingService.check_monthly_quota(_FakeAcc(quota=0), "t")
    # 未超额
    assert await BillingService.check_monthly_quota(
        _FakeAcc(quota=1000, used=500,
                 period_end=datetime.utcnow() + timedelta(days=10)), "t")
    # 超额且周期内
    assert not await BillingService.check_monthly_quota(
        _FakeAcc(quota=1000, used=1500,
                 period_end=datetime.utcnow() + timedelta(days=10)), "t")
    # 超额但周期已过（等待滚动，放行）
    assert await BillingService.check_monthly_quota(
        _FakeAcc(quota=1000, used=1500,
                 period_end=datetime.utcnow() - timedelta(days=1)), "t")
