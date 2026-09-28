"""Commerce request correlation IDs, scoped to the current async context."""
from __future__ import annotations

import uuid
from contextvars import ContextVar

INBOUND_HEADERS = ("x-request-id", "x-correlation-id")
_trace_id: ContextVar[str] = ContextVar("commerce_trace_id", default="")


def get_trace_id() -> str:
    return _trace_id.get()


def set_trace_id(value: str):
    return _trace_id.set((value or "").strip()[:64])


def reset_trace_id(token) -> None:
    _trace_id.reset(token)


def new_trace_id() -> str:
    return uuid.uuid4().hex


def trace_id_from_headers(headers) -> str:
    for name in INBOUND_HEADERS:
        value = (headers.get(name) or "").strip()
        if value:
            return value[:64]
    return new_trace_id()
