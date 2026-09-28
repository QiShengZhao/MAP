"""Thor's internal model API owns budget, tenant token and usage accounting."""
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from thor.llm_runtime.budget import BudgetExceeded, BudgetGuard
from thor.llm_runtime.model_router import ModelRouter
from thor.platform.api import routes_internal
from thor.platform_services.billing import BillingService
from thor.platform_services.cost_timeseries import CostTimeseries
from thor.platform_services.policy import PolicyService


class FakeDb:
    def __init__(self):
        self.rows = []
        self.commits = 0

    def add(self, row):
        self.rows.append(row)

    async def commit(self):
        self.commits += 1

    async def rollback(self):
        pass


def _request():
    return routes_internal.ModelChatIn(
        tenant_id="tenant-1", model="deepseek-chat", purpose="erp_ai",
        messages=[{"role": "user", "content": "hello"}], tools=None)


@pytest.mark.asyncio
async def test_model_rpc_reserves_settles_and_records_usage(monkeypatch):
    fake = SimpleNamespace(
        estimate_tokens=lambda _messages: (20, 5),
        estimate_cost_usd=lambda *_args: 0.01,
        chat=AsyncMock(return_value=SimpleNamespace(
            content="hello", usage={"prompt": 20, "completion": 5},
            cost_usd=0.006, tool_calls=[])),
    )
    monkeypatch.setattr(ModelRouter, "get", lambda: fake)
    monkeypatch.setattr(routes_internal, "set_service_context", AsyncMock())
    monkeypatch.setattr(PolicyService, "get", AsyncMock(return_value=object()))
    monkeypatch.setattr(BillingService, "get_tenant_newapi_token",
                        AsyncMock(return_value="tenant-token"))
    reserve = AsyncMock()
    settle = AsyncMock()
    monkeypatch.setattr(BudgetGuard, "reserve", reserve)
    monkeypatch.setattr(BudgetGuard, "settle", settle)
    monkeypatch.setattr(CostTimeseries, "record", AsyncMock())
    db = FakeDb()

    result = await routes_internal.internal_model_chat(_request(), db=db)

    assert result["content"] == "hello"
    assert reserve.await_args.args[0] == "tenant-1"
    assert settle.await_args.args[-2:] == (0.01, 0.006)
    fake.chat.assert_awaited_once()
    assert fake.chat.await_args.kwargs["tenant_token"] == "tenant-token"
    assert len(db.rows) == 1
    assert db.rows[0].quantity == 25
    assert db.rows[0].detail["source"] == "erp_ai"
    assert db.commits == 1


@pytest.mark.asyncio
async def test_budget_denial_does_not_call_model(monkeypatch):
    fake = SimpleNamespace(
        estimate_tokens=lambda _messages: (20, 5),
        estimate_cost_usd=lambda *_args: 0.01,
        chat=AsyncMock(),
    )
    monkeypatch.setattr(ModelRouter, "get", lambda: fake)
    monkeypatch.setattr(routes_internal, "set_service_context", AsyncMock())
    monkeypatch.setattr(PolicyService, "get", AsyncMock(return_value=object()))
    monkeypatch.setattr(BudgetGuard, "reserve", AsyncMock(
        side_effect=BudgetExceeded("tenant_daily", 2.0, 2.0)))
    with pytest.raises(HTTPException) as error:
        await routes_internal.internal_model_chat(_request(), db=FakeDb())
    assert error.value.status_code == 429
    fake.chat.assert_not_awaited()
