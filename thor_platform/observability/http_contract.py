"""Request correlation and safe HTTP error contracts for commerce services."""
from __future__ import annotations

import logging
import re
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

from thor.platform.infra.trace import (get_trace_id, new_trace_id, reset_trace_id,
                             set_trace_id, trace_id_from_headers)


log = logging.getLogger("observability.http")
_LEAK = re.compile(
    r"(?i)(?:traceback \(most recent call last\)|postgres(?:ql)?://|"
    r"mysql://|redis://|mongodb(?:\+srv)?://|\beyJ[\w-]+\.[\w-]+\.[\w-]+\b|"
    r"(?:jwt|secret|password|token|dsn|api[_-]?key|access[_-]?token|"
    r"refresh[_-]?token|authorization|cookie|private[_-]?key)\s*[=:]\s*\S+|"
    r"(?:/Users/|/private/|/var/|/tmp/|/home/|/app/|/workspace/|"
    r"site-packages/|[A-Za-z]:\\\\))")


def _request_id() -> str:
    return get_trace_id() or new_trace_id()


def _message(detail: Any, status_code: int) -> str:
    fallback = {
        400: "bad request", 401: "authentication required",
        403: "forbidden", 404: "not found", 409: "conflict",
        422: "request validation failed", 429: "too many requests",
        500: "request failed", 503: "service unavailable",
    }.get(status_code, "request failed")
    value = ""
    if isinstance(detail, str) and detail:
        value = detail
    elif isinstance(detail, dict):
        for key in ("message", "error", "detail"):
            candidate = detail.get(key)
            if isinstance(candidate, str) and candidate:
                value = candidate
                break
    elif isinstance(detail, list):
        return fallback
    if not value or _LEAK.search(value):
        return fallback
    return value[:240]


def _safe_issues(detail: list) -> list[dict]:
    safe = []
    for issue in detail:
        if not isinstance(issue, dict):
            continue
        safe.append({"type": str(issue.get("type", "")),
                     "loc": issue.get("loc", []),
                     "msg": _message(str(issue.get("msg", "")), 422)})
    return safe


def _safe_details(detail: dict) -> dict:
    """Keep useful business reason/path fields without copying arbitrary data."""
    safe = {}
    for key in ("reason", "path", "component", "status", "release_blocker",
                "field", "action", "code", "missing"):
        value = detail.get(key)
        if isinstance(value, str) and value and not _LEAK.search(value):
            safe[key] = value[:240]
        elif isinstance(value, (int, float, bool)):
            safe[key] = value
        elif isinstance(value, list) and all(isinstance(item, str) for item in value):
            cleaned = [item[:120] for item in value if not _LEAK.search(item)]
            if cleaned:
                safe[key] = cleaned
    return safe


def _code(status_code: int) -> str:
    return {
        400: "bad_request", 401: "unauthorized", 403: "forbidden",
        404: "not_found", 409: "conflict", 422: "validation_error",
        429: "rate_limited", 500: "internal_error",
        502: "bad_gateway", 503: "service_unavailable",
    }.get(status_code, "http_error")


def structured_error(status_code: int, detail: Any, request_id: str) -> dict:
    message = _message(detail, status_code)
    error = {"code": _code(status_code), "message": message,
             "request_id": request_id}
    if isinstance(detail, dict):
        if isinstance(detail.get("code"), str) and detail["code"].strip():
            error["code"] = detail["code"].strip()[:80]
        details = _safe_details(detail)
        if details:
            error["details"] = details
    if isinstance(detail, list):
        error["issues"] = _safe_issues(detail)
    return {"detail": message, "error": error, "request_id": request_id}


def error_response(status_code: int, detail: Any, request_id: str | None = None,
                   headers: dict[str, str] | None = None) -> JSONResponse:
    rid = request_id or _request_id()
    response_headers = dict(headers or {})
    response_headers["X-Request-Id"] = rid
    return JSONResponse(structured_error(status_code, detail, rid),
                        status_code=status_code, headers=response_headers)


def install_http_contract(app: FastAPI, *, include_trace_middleware: bool = True) -> None:
    """Install correlation middleware and secret-safe exception handlers."""
    if include_trace_middleware:
        @app.middleware("http")
        async def request_correlation(request: Request, call_next):
            token = set_trace_id(trace_id_from_headers(request.headers))
            try:
                response = await call_next(request)
                response.headers["X-Request-Id"] = _request_id()
                return response
            finally:
                reset_trace_id(token)

    @app.exception_handler(StarletteHTTPException)
    async def http_exception(request: Request, exc: StarletteHTTPException):
        del request
        return error_response(exc.status_code, exc.detail,
                              headers=dict(exc.headers or {}))

    @app.exception_handler(RequestValidationError)
    async def validation_exception(request: Request, exc: RequestValidationError):
        del request
        return error_response(422, exc.errors())

    @app.exception_handler(Exception)
    async def unhandled_exception(request: Request, exc: Exception):
        del request, exc
        rid = _request_id()
        log.exception("unhandled HTTP error request_id=%s", rid)
        return error_response(500, "internal server error", rid)
