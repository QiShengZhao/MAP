"""二期批次 A · T-COST 验收 #1：ERP AI 用量按租户可见、可计费。

**为什么这条比看起来重要**：`/v1/usage/summary` 与 `billing_reporter` 向 Stripe
上报 metered usage 都读 `UsageRecord`。ERP AI 只记 CostTimeseries 不记
`UsageRecord` 的话，后果不只是 Console 看不到用量——**这部分 token 成本平台
自己吃了，租户侧收不到钱**。
"""
from types import SimpleNamespace

import pytest
from sqlalchemy import select

from app.domain.models import UsageRecord
from services.shop_erp.erp_ai import _record_token_usage


def _result(prompt=900, completion=180, cost=0.000432):
    return SimpleNamespace(usage={"prompt": prompt, "completion": completion},
                           cost_usd=cost, content="ok")


@pytest.mark.asyncio
async def test_token_usage_is_attributed_to_tenant(db_session):
    _record_token_usage(db_session, "t-usage-1", "deepseek-chat", _result())
    await db_session.commit()

    row = await db_session.scalar(select(UsageRecord).where(
        UsageRecord.tenant_id == "t-usage-1"))
    assert row is not None, "ERP AI 用量没落库 → Console 查不到且计费漏计"
    assert row.kind == "tokens", "kind 必须与 billing_reporter 的口径一致"
    assert row.quantity == 1080
    assert row.detail["prompt"] == 900
    assert row.detail["completion"] == 180
    assert row.detail["by_model"] == {"deepseek-chat": 1080}
    assert row.detail["source"] == "erp_ai", "要能与 Run 执行的用量分开看"


@pytest.mark.asyncio
async def test_zero_token_calls_are_not_recorded(db_session):
    """网关没回 usage 时不记空账——0 量的行只会污染报表。"""
    _record_token_usage(db_session, "t-usage-2", "m", _result(0, 0))
    _record_token_usage(db_session, "t-usage-2", "m",
                        SimpleNamespace(usage=None, cost_usd=0.0))
    await db_session.commit()
    rows = (await db_session.scalars(select(UsageRecord).where(
        UsageRecord.tenant_id == "t-usage-2"))).all()
    assert rows == []


def test_usage_record_never_breaks_the_business_call():
    """计量是旁路：写不进去也不能把已经成功的 AI 调用变成失败。"""
    class Broken:
        def add(self, _):
            raise RuntimeError("db gone")

    _record_token_usage(Broken(), "t-usage-3", "m", _result())  # 不抛即通过


@pytest.mark.asyncio
async def test_usage_summary_endpoint_sees_erp_ai_tokens(client):
    """端到端：落库的用量能从 /v1/usage/summary 按租户查出来（验收 #1）。"""
    reg = (await client.post("/v1/auth/register", json={
        "email": "erpusage@x.com", "password": "Str0ng!Passw0rd",
        "tenant_name": "erp-usage"})).json()
    tok = (await client.post("/v1/auth/login", json={
        "email": "erpusage@x.com",
        "password": "Str0ng!Passw0rd"})).json()["access_token"]

    from app.infra import db as db_mod
    async with db_mod.SessionLocal() as s:
        _record_token_usage(s, reg["tenant_id"], "deepseek-chat", _result())
        await s.commit()

    r = await client.get("/v1/usage/summary",
                         headers={"Authorization": f"Bearer {tok}"})
    assert r.status_code == 200, r.text
    assert r.json().get("tokens") == 1080
