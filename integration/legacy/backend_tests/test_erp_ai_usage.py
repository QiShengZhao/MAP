"""ERP AI usage accounting crosses the application boundary through Platform RPC."""
from types import SimpleNamespace

import pytest

from MAPstore.services.shop_erp.erp_ai import _record_token_usage

pytestmark = pytest.mark.asyncio


def _result(prompt=900, completion=180, cost=0.000432):
    return SimpleNamespace(usage={"prompt": prompt, "completion": completion},
                           cost_usd=cost, content="ok")


@pytest.fixture
def platform_usage_rpc(monkeypatch):
    from thor.core.config import settings
    from thor.platform.infra.service_client import platform_client

    monkeypatch.setattr(settings, "PLATFORM_SERVICE_URL", "http://platform.test")
    calls = []

    async def record_usage(payload, db=None):
        calls.append((payload, db))
        return True

    monkeypatch.setattr(platform_client, "record_usage", record_usage)
    return calls


async def test_token_usage_is_attributed_to_tenant(platform_usage_rpc):
    await _record_token_usage("t-usage-1", "deepseek-chat", _result())

    assert len(platform_usage_rpc) == 1
    payload, db = platform_usage_rpc[0]
    assert db is None
    assert payload["tenant_id"] == "t-usage-1"
    assert payload["kind"] == "tokens"
    assert payload["quantity"] == 1080
    assert payload["detail"]["prompt"] == 900
    assert payload["detail"]["completion"] == 180
    assert payload["detail"]["by_model"] == {"deepseek-chat": 1080}
    assert payload["detail"]["source"] == "erp_ai"


async def test_usage_is_owned_and_committed_by_platform_rpc(platform_usage_rpc):
    """ERP passes no local session; Platform owns usage persistence/transaction."""
    await _record_token_usage("t-usage-tx", "m", _result())
    assert len(platform_usage_rpc) == 1
    payload, db = platform_usage_rpc[0]
    assert db is None
    assert payload["tenant_id"] == "t-usage-tx"


async def test_zero_token_calls_are_not_recorded(platform_usage_rpc):
    """网关没回 usage 时不记空账——0 量的行只会污染报表。"""
    await _record_token_usage("t-usage-2", "m", _result(0, 0))
    await _record_token_usage("t-usage-2", "m",
                              SimpleNamespace(usage=None, cost_usd=0.0))
    assert platform_usage_rpc == []


async def test_usage_record_never_breaks_the_business_call(monkeypatch):
    """计量是旁路：写不进去也不能把已经成功的 AI 调用变成失败。"""
    from thor.core.config import settings
    from thor.platform.infra.service_client import platform_client

    monkeypatch.setattr(settings, "PLATFORM_SERVICE_URL", "http://platform.test")

    async def _boom(*_a, **_kw):
        raise RuntimeError("db gone")

    monkeypatch.setattr(platform_client, "record_usage", _boom)
    await _record_token_usage("t-usage-3", "m", _result())  # 不抛即通过


async def test_usage_summary_endpoint_sees_erp_ai_tokens(client):
    """端到端：落库的用量能从 /v1/usage/summary 按租户查出来（验收 #1）。"""
    reg = (await client.post("/v1/auth/register", json={
        "email": "erpusage@x.com", "password": "Str0ng!Passw0rd",
        "tenant_name": "erp-usage"})).json()
    tok = (await client.post("/v1/auth/login", json={
        "email": "erpusage@x.com",
        "password": "Str0ng!Passw0rd"})).json()["access_token"]

    await _record_token_usage(reg["tenant_id"], "deepseek-chat", _result())

    r = await client.get("/v1/usage/summary",
                         headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 200, r.text
    assert r.json().get("tokens") == 1080
