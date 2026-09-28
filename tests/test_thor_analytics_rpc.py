"""Thor keeps metric execution and response shaping inside its authority."""
from unittest.mock import AsyncMock

import pytest

from thor.platform.api import routes_internal


@pytest.mark.asyncio
async def test_analytics_rpc_rebuilds_db_dimension_on_thor_side(monkeypatch):
    query = AsyncMock(return_value={"rows": []})
    monkeypatch.setattr("thor.data.analytics.data_api.data_api.query_async", query)
    monkeypatch.setattr(routes_internal, "set_service_context", AsyncMock())
    db = object()
    request = routes_internal.AnalyticsQueryIn(
        metric="commerce_overview", tenant_id="t1", env="prod",
        dimensions=["tenant", "day"], shape=True)
    monkeypatch.setattr("thor.data.analytics.data_api.shape_endpoint_response",
                        lambda metric, result: {"metric": metric, **result})
    result = await routes_internal.internal_analytics_query(request, db=db)
    assert result == {"result": {"metric": "commerce_overview", "rows": []}}
    assert query.await_args.kwargs["dimensions"]["_db"] is db
