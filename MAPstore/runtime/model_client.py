"""Commerce DTO client for Thor-owned model routing and cost controls."""
from __future__ import annotations

import json
from dataclasses import dataclass, field

import httpx
from fastapi import HTTPException

from MAPstore.runtime.service_client import CommerceServiceClient


class CommerceModelBudgetExceeded(Exception):
    def __init__(self, scope: str):
        self.scope = scope
        super().__init__(f"model budget exceeded: {scope}")


@dataclass(frozen=True)
class CommerceToolCall:
    id: str
    name: str
    args: dict


@dataclass(frozen=True)
class CommerceModelTurn:
    content: str = ""
    tool_calls: tuple[CommerceToolCall, ...] = ()
    usage: dict = field(default_factory=dict)
    cost_usd: float = 0.0

    def as_message(self) -> dict:
        message = {"role": "assistant", "content": self.content or None}
        if self.tool_calls:
            message["tool_calls"] = [
                {"id": call.id, "type": "function",
                 "function": {"name": call.name,
                              "arguments": json.dumps(call.args, ensure_ascii=False)}}
                for call in self.tool_calls]
        return message


class CommerceModelClient(CommerceServiceClient):
    url_setting = "THOR_PLATFORM_SERVICE_URL"
    request_timeout = httpx.Timeout(90.0, connect=2.0)

    async def chat(self, *, tenant_id: str, model: str, purpose: str,
                   messages: list[dict], tools: list[dict] | None = None,
                   timeout_seconds: int = 60) -> CommerceModelTurn:
        if not self.remote:
            raise HTTPException(503, "Thor model service URL unavailable")
        try:
            data = await self._call("POST", "/internal/platform/model/chat", json={
                "tenant_id": tenant_id, "model": model,
                "purpose": purpose, "messages": messages, "tools": tools,
                "timeout_seconds": timeout_seconds})
        except HTTPException as exc:
            if exc.status_code == 429 and isinstance(exc.detail, dict):
                raise CommerceModelBudgetExceeded(
                    str(exc.detail.get("scope") or "unknown")) from exc
            raise
        if (not isinstance(data, dict)
                or not isinstance(data.get("content"), str)
                or not isinstance(data.get("usage"), dict)
                or not isinstance(data.get("tool_calls"), list)):
            raise HTTPException(502, "Thor returned an invalid model DTO")
        try:
            calls = tuple(CommerceToolCall(
                id=str(item["id"]), name=str(item["name"]),
                args=dict(item["args"])) for item in data["tool_calls"])
            return CommerceModelTurn(
                content=data["content"], tool_calls=calls,
                usage=data["usage"], cost_usd=float(data.get("cost_usd") or 0.0))
        except (KeyError, TypeError, ValueError) as exc:
            raise HTTPException(502, "Thor returned an invalid model DTO") from exc


model_client = CommerceModelClient()
