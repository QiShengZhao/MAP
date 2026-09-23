import json
from types import SimpleNamespace

from fastapi import HTTPException
import pytest

from thor.api import routes_run
from thor.domain.models import Run, RunStatus


async def _seed_waiting_run(db, tenant_id: str) -> None:
    db.add(Run(
        tenant_id=tenant_id,
        session_id="session-1",
        user_id="user-1",
        status=RunStatus.waiting_children,
    ))
    await db.commit()


async def test_risk_throttle_counts_waiting_children_as_active(
        db_session, redis, monkeypatch) -> None:
    tenant_id = "risk-quota-tenant"
    await _seed_waiting_run(db_session, tenant_id)
    await redis.set(
        f"risk:throttle:{tenant_id}",
        json.dumps({"max_concurrent_runs": 1}),
    )

    async def _get_redis():
        return redis

    monkeypatch.setattr(routes_run, "get_redis", _get_redis)

    with pytest.raises(HTTPException) as exc:
        await routes_run.check_risk_gates(tenant_id, db_session)

    assert exc.value.status_code == 429
    assert exc.value.detail == "tenant throttled by risk control"


async def test_policy_concurrency_counts_waiting_children_as_active(
        db_session, monkeypatch) -> None:
    tenant_id = "policy-quota-tenant"
    await _seed_waiting_run(db_session, tenant_id)

    async def _noop(*args, **kwargs):
        return None

    async def _policy(*args, **kwargs):
        return SimpleNamespace(max_concurrent_runs=1)

    monkeypatch.setattr(routes_run, "check_workspace", _noop)
    monkeypatch.setattr(routes_run, "check_risk_gates", _noop)
    monkeypatch.setattr(routes_run.PolicyService, "get", _policy)
    monkeypatch.setattr(
        routes_run, "resolve_active_application", _noop)

    request = routes_run.CreateMessageReq(
        workspace_id="workspace-1", content="delegate this task",
        application_id="application-1")
    auth = SimpleNamespace(tenant_id=tenant_id, user_id="user-1")

    with pytest.raises(HTTPException) as exc:
        await routes_run.create_message(request, auth=auth, db=db_session)

    assert exc.value.status_code == 429
    assert exc.value.detail == "concurrent run quota exceeded"
