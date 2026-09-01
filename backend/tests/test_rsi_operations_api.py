"""3C6-4 RSI operations API: auth, tenant isolation and real pacing usage."""
import json
from datetime import datetime, timedelta

from app.domain.model_registry_models import ModelProvider
from app.domain.rsi_models import RsiDeploymentRecord
from app.domain.optimization_models import (
    OptimizationCandidateRecord,
    OptimizationJobRecord,
)
from app.domain.version_models import PlaybookVersion
from app.infra.optimization_repo import candidate_evidence_digest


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


def _route_job(job_id: str, candidate_key: str,
               weights: dict[str, float]):
    target = "commerce.default"
    encoded = json.dumps(weights, sort_keys=True, separators=(",", ":"))
    params = {"route_weights": encoded}
    payload = {"weights": weights, "objective": 0.9}
    audit = {
        "gate": {
            "approved": True,
            "reason": "approved",
            "change_type": "model",
            "rsi_level": "L-A",
            "target": target,
            "description": "operator-approved route",
        },
        "human_confirmation": {
            "confirmed_by": "route-reviewer@example.test",
            "confirmed_at": "2026-08-31T12:00:00+00:00",
            "actor_role": "platform_operator",
            "note": "reviewed",
        },
        "candidate_digest": candidate_evidence_digest(
            change_type="model",
            rsi_level="L-A",
            target=target,
            params=params,
            payload=payload,
        ),
    }
    return (
        OptimizationJobRecord(
            id=job_id,
            tenant_id="tenant-a",
            kind="l_a_model_route",
            status="closed",
            objective_metric="route_objective",
            objective_direction="maximize",
            search_space={"choices": {"route_weights": [encoded]}},
        ),
        OptimizationCandidateRecord(
            tenant_id="tenant-a",
            job_id=job_id,
            candidate_key=candidate_key,
            change_type="model",
            rsi_level="L-A",
            target=target,
            params=params,
            payload=payload,
            status="evaluated",
            score=0.9,
            reward=0,
            rank=1,
            applied=True,
            human_confirmed_by="route-reviewer@example.test",
            human_confirmed_at="2026-08-31T12:00:00+00:00",
            human_confirmed_role="platform_operator",
            apply_audit=audit,
        ),
    )


async def test_model_route_policy_apply_list_and_compare_and_set_rollback(
        client, db_session):
    admin = await _platform_admin(
        client, db_session, email="route-admin@example.com")
    tampered_job, tampered_candidate = _route_job(
        "route-api-job-tampered", "route-api-candidate-tampered",
        {"provider-a": 1})
    tampered_encoded = json.dumps(
        {"provider-b": 1}, sort_keys=True, separators=(",", ":"))
    tampered_candidate.params = {"route_weights": tampered_encoded}
    tampered_candidate.payload = {
        "weights": {"provider-b": 1}, "objective": 0.9}
    db_session.add_all([
        ModelProvider(
            tenant_id="tenant-a", env="prod", name="provider-a",
            provider_type="openai", config={"secret_ref": "secret://a"}),
        ModelProvider(
            tenant_id="tenant-a", env="prod", name="provider-b",
            provider_type="openai", config={"secret_ref": "secret://b"}),
        *_route_job("route-api-job-1", "route-api-candidate-1",
                    {"provider-a": 8, "provider-b": 2}),
        *_route_job("route-api-job-2", "route-api-candidate-2",
                    {"provider-a": 1, "provider-b": 9}),
        tampered_job,
        tampered_candidate,
    ])
    await db_session.commit()

    body1 = {
        "tenant_id": "tenant-a", "env": "prod",
        "job_id": "route-api-job-1",
        "candidate_key": "route-api-candidate-1",
    }
    first = await client.post(
        "/v1/rsi/model-route-policies/apply", headers=admin, json=body1)
    assert first.status_code == 200, first.text
    assert first.json()["weights"] == {"provider-a": 0.8, "provider-b": 0.2}

    # The serving endpoint accepts identities only; raw client weights are a
    # schema error rather than an alternate bypass around persisted evidence.
    smuggled = await client.post(
        "/v1/rsi/model-route-policies/apply", headers=admin,
        json={**body1, "weights": {"provider-b": 1}})
    assert smuggled.status_code == 422
    tampered = await client.post(
        "/v1/rsi/model-route-policies/apply", headers=admin, json={
            "tenant_id": "tenant-a", "env": "prod",
            "job_id": "route-api-job-tampered",
            "candidate_key": "route-api-candidate-tampered",
        })
    assert tampered.status_code == 422
    assert "changed after gate" in tampered.text

    second = await client.post(
        "/v1/rsi/model-route-policies/apply", headers=admin, json={
            "tenant_id": "tenant-a", "env": "prod",
            "job_id": "route-api-job-2",
            "candidate_key": "route-api-candidate-2",
        })
    assert second.status_code == 200, second.text
    assert second.json()["version"] == 2

    listed = await client.get(
        "/v1/rsi/model-route-policies?tenant_id=tenant-a&env=prod",
        headers=admin)
    assert listed.status_code == 200
    assert {(row["version"], row["status"])
            for row in listed.json()["policies"]} == {
                (1, "superseded"), (2, "active")}

    rollback_body = {
        "tenant_id": "tenant-a",
        "idempotency_key": "incident-route-api-1",
        "reason": "provider-b error spike",
    }
    rolled_back = await client.post(
        f"/v1/rsi/model-route-policies/{second.json()['id']}/rollback",
        headers=admin, json=rollback_body)
    assert rolled_back.status_code == 200, rolled_back.text
    assert rolled_back.json()["version"] == 3
    assert rolled_back.json()["weights"] == first.json()["weights"]
    replay = await client.post(
        f"/v1/rsi/model-route-policies/{second.json()['id']}/rollback",
        headers=admin, json=rollback_body)
    assert replay.status_code == 200
    assert replay.json()["id"] == rolled_back.json()["id"]

    stale = await client.post(
        f"/v1/rsi/model-route-policies/{second.json()['id']}/rollback",
        headers=admin, json={**rollback_body,
                             "idempotency_key": "incident-route-api-stale"})
    assert stale.status_code == 409
