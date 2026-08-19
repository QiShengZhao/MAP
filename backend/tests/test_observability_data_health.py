"""#40/#42：管道心跳观测 + 数据健康基线。"""
import pytest
from sqlalchemy import select

from app.domain.models import BillingAccount, User


async def _register(client, email, tenant_name):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    r = await client.post("/v1/auth/register",
                          json={**cred, "tenant_name": tenant_name})
    assert r.status_code in (200, 201), r.text
    body = r.json()
    tok = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return body, {"Authorization": f"Bearer {tok}"}


async def _make_admin(client, db_session, email="obs-boss@x.com"):
    body, _ = await _register(client, email, "obs-desk")
    user = await db_session.scalar(select(User).where(User.email == email))
    user.is_platform_admin = True
    await db_session.commit()
    tok = (await client.post("/v1/auth/login",
                             json={"email": email,
                                   "password": "Str0ng!Passw0rd"})).json()[
        "access_token"]
    return body, {"Authorization": f"Bearer {tok}"}


@pytest.mark.asyncio
async def test_register_seeds_billing_account(client, db_session):
    body, _ = await _register(client, "bill-seed@x.com", "bill-seed")
    acc = await db_session.get(BillingAccount, body["tenant_id"])
    assert acc is not None


@pytest.mark.asyncio
async def test_pipeline_and_data_health_endpoints(client, db_session, redis):
    _, h = await _make_admin(client, db_session)
    from app.platform_services.pipeline_health import beat
    await beat("event-relay", redis)
    await beat("audit-writer", redis)
    await beat("risk-consumer", redis)
    await beat("scheduler", redis)
    await beat("outcome_settler", redis)
    await beat("analytics_pg_sync", redis)
    # routine_load_monitor is enabled by default and therefore its dedicated
    # heartbeat is part of the healthy pipeline baseline.
    await beat("doris_routine_load", redis)

    pipes = (await client.get("/v1/platform/observability/pipelines",
                              headers=h)).json()
    assert pipes["status"] == "ok"
    assert pipes["unhealthy"] == 0

    health = (await client.get("/v1/platform/data-health", headers=h)).json()
    assert "counts" in health and "billing_accounts" in health["counts"]
    assert health["counts"]["billing_accounts"] >= 1

    seeded = (await client.post("/v1/platform/data-health/seed-baseline",
                                headers=h)).json()
    assert "report" in seeded
    assert seeded["report"]["counts"]["risk_rules"] >= 1
