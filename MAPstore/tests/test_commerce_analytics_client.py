"""Commerce analytics consumes a Thor DTO rather than importing Thor code."""
from datetime import datetime
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from MAPstore.runtime.analytics_client import CommerceAnalyticsClient


@pytest.mark.asyncio
async def test_analytics_client_serializes_only_public_query_dimensions(monkeypatch):
    client = CommerceAnalyticsClient()
    monkeypatch.setattr(type(client), "base_url", property(lambda self: "http://thor"))
    call = AsyncMock(return_value={"result": [{"product_id": "p1"}]})
    monkeypatch.setattr(client, "_call", call)
    rows = await client.query(
        "sales_by_product", tenant_id="t1", env="prod",
        since=datetime(2026, 9, 1), dimensions={"dimensions": ("product",), "_db": object()})
    assert rows == [{"product_id": "p1"}]
    body = call.await_args.kwargs["json"]
    assert body["dimensions"] == ["product"]
    assert "_db" not in str(body)


@pytest.mark.asyncio
async def test_analytics_client_fails_closed_without_thor_url(monkeypatch):
    client = CommerceAnalyticsClient()
    monkeypatch.setattr(type(client), "base_url", property(lambda self: ""))
    with pytest.raises(HTTPException) as error:
        await client.query("sales_trend", tenant_id="t1", env="prod")
    assert error.value.status_code == 503
