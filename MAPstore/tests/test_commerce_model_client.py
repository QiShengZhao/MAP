"""Commerce model requests use a Thor owner DTO, not Thor runtime modules."""
from unittest.mock import AsyncMock

import pytest
from fastapi import HTTPException

from MAPstore.runtime.model_client import CommerceModelClient


@pytest.mark.asyncio
async def test_model_turn_preserves_tool_call_conversation_contract(monkeypatch):
    client = CommerceModelClient()
    monkeypatch.setattr(type(client), "base_url", property(lambda self: "http://thor"))
    call = AsyncMock(return_value={
        "content": "", "usage": {"prompt": 10, "completion": 3},
        "cost_usd": 0.001, "tool_calls": [
            {"id": "call-1", "name": "search_products", "args": {"q": "bag"}}],
    })
    monkeypatch.setattr(client, "_call", call)
    turn = await client.chat(
        tenant_id="t-1", model="deepseek-chat", purpose="shop_ai_chat",
        messages=[{"role": "user", "content": "bag"}], tools=[{"type": "function"}])
    assert turn.tool_calls[0].name == "search_products"
    assert turn.as_message()["tool_calls"][0]["function"]["arguments"] == '{"q": "bag"}'
    call.assert_awaited_once_with(
        "POST", "/internal/platform/model/chat", json={
            "tenant_id": "t-1", "model": "deepseek-chat",
            "purpose": "shop_ai_chat", "messages": [{"role": "user", "content": "bag"}],
            "tools": [{"type": "function"}], "timeout_seconds": 60,
        })


@pytest.mark.asyncio
async def test_model_client_fails_closed_without_thor_url(monkeypatch):
    client = CommerceModelClient()
    monkeypatch.setattr(type(client), "base_url", property(lambda self: ""))
    with pytest.raises(HTTPException) as error:
        await client.chat(tenant_id="t-1", model="m", purpose="erp_ai",
                          messages=[{"role": "user", "content": "x"}])
    assert error.value.status_code == 503
