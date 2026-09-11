"""二期批次 A · T-COST 验收 #1：ERP AI 用量按租户可见、可计费。

**为什么这条比看起来重要**：`/v1/usage/summary` 与 `billing_reporter` 向 Stripe
上报 metered usage 都读 `UsageRecord`。ERP AI 只记 CostTimeseries 不记
`UsageRecord` 的话，后果不只是 Console 看不到用量——**这部分 token 成本平台
自己吃了，租户侧收不到钱**。
"""
from types import SimpleNamespace

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from thor.domain.models import UsageRecord
from thor_platform import db as db_mod
from MAPstore.services.shop_erp.erp_ai import _record_token_usage

pytestmark = pytest.mark.asyncio


def _result(prompt=900, completion=180, cost=0.000432):
    return SimpleNamespace(usage={"prompt": prompt, "completion": completion},
                           cost_usd=cost, content="ok")


@pytest.fixture
async def platform_db(db_engine, monkeypatch):
    """把平台会话指向测试库，并返回一个读它的会话。

    `_record_token_usage` 自开 PLATFORM 会话写库（usage_records 属平台域，而
    ERP 端点跑在 CATALOG 会话上，见 db_bindings 的归属注释），不再接收调用方
    的 session。要读到它写的行，就得让 session_for(PLATFORM) 落到同一个引擎
    ——它经 session_maker 回落到 db.SessionLocal，patch 这里即可。
    """
    factory = async_sessionmaker(db_engine, expire_on_commit=False)
    monkeypatch.setattr(db_mod, "SessionLocal", factory)
    async with factory() as s:
        yield s


async def test_token_usage_is_attributed_to_tenant(platform_db):
    await _record_token_usage("t-usage-1", "deepseek-chat", _result())

    row = await platform_db.scalar(select(UsageRecord).where(
        UsageRecord.tenant_id == "t-usage-1"))
    assert row is not None, "ERP AI 用量没落库 → Console 查不到且计费漏计"
    assert row.kind == "tokens", "kind 必须与 billing_reporter 的口径一致"
    assert row.quantity == 1080
    assert row.detail["prompt"] == 900
    assert row.detail["completion"] == 180
    assert row.detail["by_model"] == {"deepseek-chat": 1080}
    assert row.detail["source"] == "erp_ai", "要能与 Run 执行的用量分开看"


async def test_usage_is_written_in_its_own_transaction(platform_db):
    """计量走独立事务：token 已经花掉了，凭据不该随业务请求回滚一起消失。"""
    await _record_token_usage("t-usage-tx", "m", _result())
    # 没有任何外部 commit，行也必须已经落库
    row = await platform_db.scalar(select(UsageRecord).where(
        UsageRecord.tenant_id == "t-usage-tx"))
    assert row is not None, "用量若依赖调用方 commit，业务回滚会把计费一起丢掉"


async def test_zero_token_calls_are_not_recorded(platform_db):
    """网关没回 usage 时不记空账——0 量的行只会污染报表。"""
    await _record_token_usage("t-usage-2", "m", _result(0, 0))
    await _record_token_usage("t-usage-2", "m",
                              SimpleNamespace(usage=None, cost_usd=0.0))
    rows = (await platform_db.scalars(select(UsageRecord).where(
        UsageRecord.tenant_id == "t-usage-2"))).all()
    assert rows == []


async def test_usage_record_never_breaks_the_business_call(monkeypatch):
    """计量是旁路：写不进去也不能把已经成功的 AI 调用变成失败。"""
    def _boom(*_a, **_kw):
        raise RuntimeError("db gone")

    monkeypatch.setattr(db_mod, "session_maker", _boom)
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
