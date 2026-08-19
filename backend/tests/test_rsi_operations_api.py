"""3C6-4 RSI operations API: auth, tenant isolation and real pacing usage."""
from datetime import datetime, timedelta

from app.domain.rsi_models import RsiDeploymentRecord
from app.domain.optimization_models import OptimizationJobRecord
from app.domain.version_models import PlaybookVersion


async def _register(client, email, tenant_name):
    cred = {"email": email, "password": "Str0ng!Passw0rd"}
    await client.post("/v1/auth/register", json={**cred, "tenant_name": tenant_name})
    token = (await client.post("/v1/auth/login", json=cred)).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


async def _platform_admin(client, db, email="rsi-admin@example.com"):
    await _register(client, email, "rsi-admin-tenant")
    from sqlalchemy import select
    from app.domain.models import User
    user = await db.scalar(select(User).where(User.email == email))
    user.is_platform_admin = True
    await db.commit()
    token = (await client.post("/v1/auth/login", json={
        "email": email, "password": "Str0ng!Passw0rd"})).json()["access_token"]
    return {"Authorization": f"Bearer {token}"}


async def test_rsi_operations_require_platform_admin(client, db_session):
    assert (await client.get("/v1/rsi/playbooks")).status_code == 401
    member = await _register(client, "rsi-member@example.com", "rsi-member")
    assert (await client.get("/v1/rsi/playbooks", headers=member)).status_code == 403


async def test_rsi_operations_are_tenant_isolated_and_pacing_is_persisted(
        client, db_session):
    admin = await _platform_admin(client, db_session)
    now = datetime.utcnow()
    db_session.add_all([
        PlaybookVersion(tenant_id="tenant-a", entity_id="pb-a", playbook_id="pb-a",
                        version=1, content_snapshot={"threshold": 1}),
        PlaybookVersion(tenant_id="tenant-b", entity_id="pb-b", playbook_id="pb-b",
                        version=1, content_snapshot={"threshold": 2}),
        RsiDeploymentRecord(tenant_id="tenant-a", env="prod", resource_key="pb-a",
                            deployed_at=now - timedelta(days=1)),
        RsiDeploymentRecord(tenant_id="tenant-a", env="prod", resource_key="pb-a",
                            deployed_at=now - timedelta(days=2)),
        RsiDeploymentRecord(tenant_id="tenant-a", env="prod", resource_key="old",
                            deployed_at=now - timedelta(days=10)),
        OptimizationJobRecord(id="job-a", tenant_id="tenant-a", kind="playbook",
                              status="closed", objective_metric="revenue",
                              objective_direction="maximize", search_space={}),
        OptimizationJobRecord(id="job-b", tenant_id="tenant-b", kind="prompt",
                              status="evaluated", objective_metric="latency",
                              objective_direction="minimize", search_space={}),
    ])
    await db_session.commit()

    # Admin's own tenant has no rows; an explicit platform-admin audit query
    # can choose a tenant, but the endpoint never defaults to all tenants.
    own = await client.get("/v1/rsi/playbooks", headers=admin)
    assert own.status_code == 200 and own.json()["playbooks"] == []
    tenant_a = await client.get("/v1/rsi/playbooks?tenant_id=tenant-a", headers=admin)
    assert [r["tenant_id"] for r in tenant_a.json()["playbooks"]] == ["tenant-a"]

    deployments = await client.get("/v1/rsi/deployments?tenant_id=tenant-a", headers=admin)
    assert deployments.status_code == 200
    assert {r["tenant_id"] for r in deployments.json()["deployments"]} == {"tenant-a"}
    jobs = await client.get("/v1/rsi/jobs?tenant_id=tenant-a", headers=admin)
    assert jobs.status_code == 200
    assert [r["id"] for r in jobs.json()["jobs"]] == ["job-a"]

    quota = await client.get("/v1/rsi/pacing?tenant_id=tenant-a&env=prod", headers=admin)
    assert quota.status_code == 200
    assert quota.json()["usage"]["deployed_count"] == 2
    assert quota.json()["usage"]["remaining"] == quota.json()["policy"]["weekly_cap"] - 2
