"""3F Signal adapter for the Redis hot layer and Data API cold authority.

The adapter deliberately keeps the existing synchronous ``SignalFeatureAdapter``
seam.  Redis and the authority are injected, which makes this module useful in
the policy pipeline without introducing a second query surface or caller SQL.
An async authority is supported only through the explicit ``features_async``
method; the synchronous path never nests or creates an event loop.
"""
from __future__ import annotations

import hashlib
import inspect
import json
import math
import re
from collections.abc import Iterable, Mapping, Sequence
from numbers import Real
from typing import Any

from .bandit import FeatureAdapterError


_SCHEMA_VERSION = 1
_KEY_PREFIX = "map:signal:v1"
_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_.:-]{0,127}$")
_MAX_DIMENSION_STRING = 256
_FORBIDDEN_DIMENSION_NAMES = frozenset({
    "sql", "query", "query_sql", "statement", "table", "where", "filter",
    "url", "uri", "endpoint", "host", "path", "credential", "secret",
    "token", "password", "authorization", "cookie", "api_key", "apikey",
})
_SQLISH_VALUE = re.compile(r"(?:\b(?:select|insert|update|delete|drop|union)\b\s|;)", re.I)
_URLISH_VALUE = re.compile(r"^[a-z][a-z0-9+.-]*://", re.I)
_CREDENTIALISH_VALUE = re.compile(
    r"(?:\b(?:token|password|secret|credential|authorization|api[_-]?key)\b\s*[:=]|\bBearer\s+)",
    re.I,
)
_SENSITIVE_PARTS = frozenset({
    "token", "password", "secret", "credential", "authorization", "cookie",
    "apikey", "privatekey", "accesstoken", "accesskey", "sessiontoken",
})


def _sensitive_name(name: str) -> bool:
    parts = tuple(part for part in re.sub(r"[^a-z0-9]+", "_", name.lower()).split("_") if part)
    compact = "".join(parts)
    return compact in _SENSITIVE_PARTS or any(part in _SENSITIVE_PARTS for part in parts)


def _finite(value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, Real):
        raise ValueError
    value = float(value)
    if not math.isfinite(value):
        raise ValueError
    return value


def _digest(value: Any) -> str:
    encoded = json.dumps(value, sort_keys=True, separators=(",", ":"),
                         ensure_ascii=True, allow_nan=False).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _close_awaitable(value: Any) -> None:
    """Close a coroutine discovered on a sync path to avoid an unawaited warning."""
    close = getattr(value, "close", None)
    if callable(close):
        close()


class RedisDataAPISignalFeatureAdapter:
    """Read a scoped, allowlisted set of numeric signals.

    ``data_api`` must be a read-only authority exposing ``query`` (or an
    explicitly async ``aquery``/``query_async`` for ``features_async``).  It is
    passed metric names and scope as structured arguments; callers cannot pass
    SQL, table names, or a tenant predicate.  Redis is a best-effort cache.
    """

    version = "signal-data-api-redis-v1"

    def __init__(self, *, tenant_id: str, env: str, metrics: Iterable[str],
                 redis_client: Any | None, data_api: Any,
                 cache_ttl_seconds: int = 30) -> None:
        if not isinstance(tenant_id, str) or not tenant_id.strip():
            raise ValueError("tenant_id is required")
        if env not in {"sim", "prod"}:
            raise ValueError("env must be sim or prod")
        if isinstance(metrics, (str, bytes)) or not isinstance(metrics, Iterable):
            raise ValueError("metrics must be a non-empty sequence")
        normalized = tuple(str(metric).strip() for metric in metrics)
        if not normalized or len(set(normalized)) != len(normalized):
            raise ValueError("metrics must be unique and non-empty")
        if any(not _NAME_RE.fullmatch(metric) or _sensitive_name(metric)
               for metric in normalized):
            raise ValueError("metrics contain an invalid name")
        if data_api is None:
            raise ValueError("data_api is required")
        if not isinstance(cache_ttl_seconds, int) or isinstance(cache_ttl_seconds, bool) \
                or cache_ttl_seconds < 1:
            raise ValueError("cache_ttl_seconds must be positive")
        self.tenant_id = tenant_id.strip()
        self.env = env
        self.metrics = normalized
        self.redis_client = redis_client
        self.data_api = data_api
        self.cache_ttl_seconds = cache_ttl_seconds
        # Raw tenant/env values never appear in a Redis key or cache payload.
        self._scope_digest = _digest({"tenant_id": self.tenant_id, "env": self.env})

    def _request(self, context: Mapping[str, Any]) -> tuple[tuple[str, ...], Mapping[str, Any]]:
        if not isinstance(context, Mapping):
            raise FeatureAdapterError("feature request invalid")
        if "tenant_id" in context and context["tenant_id"] != self.tenant_id:
            raise FeatureAdapterError("feature request scope mismatch")
        if "env" in context and context["env"] != self.env:
            raise FeatureAdapterError("feature request scope mismatch")
        selected = context.get("metrics", self.metrics)
        if not isinstance(selected, Sequence) or isinstance(selected, (str, bytes)):
            raise FeatureAdapterError("feature request invalid")
        selected = tuple(str(metric).strip() for metric in selected)
        allowed = set(self.metrics)
        if (not selected or len(set(selected)) != len(selected) or
                any(metric not in allowed for metric in selected)):
            raise FeatureAdapterError("feature request metric is not allowed")
        dimensions = context.get("dimensions", {})
        if dimensions is None:
            dimensions = {}
        if not isinstance(dimensions, Mapping):
            raise FeatureAdapterError("feature request invalid")
        safe_dimensions: dict[str, Any] = {}
        for name, value in dimensions.items():
            if (not isinstance(name, str) or name != name.strip() or
                    not _NAME_RE.fullmatch(name) or _sensitive_name(name) or
                    name.lower() in _FORBIDDEN_DIMENSION_NAMES):
                raise FeatureAdapterError("feature request invalid")
            # Dimensions are a deliberately narrow scalar schema.  In
            # particular, nested JSON/SQL/URLs/credentials never reach the
            # authority and cannot become a second query language.
            if (isinstance(value, Mapping) or
                    (isinstance(value, Sequence) and
                     not isinstance(value, (str, bytes, bytearray)))):
                raise FeatureAdapterError("feature request invalid")
            if value is not None and not isinstance(value, (str, bool, int, float)):
                raise FeatureAdapterError("feature request invalid")
            if isinstance(value, int) and not isinstance(value, bool) and \
                    abs(value) > 2**63 - 1:
                raise FeatureAdapterError("feature request invalid")
            if isinstance(value, float) and not math.isfinite(value):
                raise FeatureAdapterError("feature request invalid")
            if isinstance(value, str) and (
                    len(value) > _MAX_DIMENSION_STRING or
                    any(ord(char) < 0x20 for char in value) or
                    _SQLISH_VALUE.search(value) or _URLISH_VALUE.search(value) or
                    _CREDENTIALISH_VALUE.search(value)):
                raise FeatureAdapterError("feature request invalid")
            try:
                json.dumps(value, allow_nan=False)
            except (TypeError, ValueError):
                raise FeatureAdapterError("feature request invalid") from None
            safe_dimensions[name] = value
        return selected, dict(sorted(safe_dimensions.items()))

    def _key(self, selected: tuple[str, ...], dimensions: Mapping[str, Any]) -> str:
        # Scope and request are both digests: no tenant, metric, or dimension
        # identifier is recoverable from a key by a cache observer.
        request_digest = _digest({"metrics": selected, "dimensions": dimensions})
        return f"{_KEY_PREFIX}:{self._scope_digest}:{request_digest}"

    @staticmethod
    def _call_kwargs(fn: Any, *, tenant_id: str, env: str,
                     dimensions: Mapping[str, Any]) -> dict[str, Any]:
        try:
            parameters = inspect.signature(fn).parameters
        except (TypeError, ValueError):
            raise FeatureAdapterError("feature authority unavailable") from None
        has_kwargs = any(parameter.kind == inspect.Parameter.VAR_KEYWORD
                         for parameter in parameters.values())
        for required in ("tenant_id", "env"):
            parameter = parameters.get(required)
            if ((parameter is not None and
                 parameter.kind == inspect.Parameter.POSITIONAL_ONLY) or
                    (not has_kwargs and parameter is None)):
                raise FeatureAdapterError("feature authority unavailable")
        if dimensions and not has_kwargs:
            parameter = parameters.get("dimensions")
            if parameter is None or parameter.kind == inspect.Parameter.POSITIONAL_ONLY:
                raise FeatureAdapterError("feature authority unavailable")
        if dimensions and parameters.get("dimensions") is not None and \
                parameters["dimensions"].kind == inspect.Parameter.POSITIONAL_ONLY:
            raise FeatureAdapterError("feature authority unavailable")
        kwargs: dict[str, Any] = {"tenant_id": tenant_id, "env": env}
        if has_kwargs or "limit" in parameters:
            kwargs["limit"] = 1
        if dimensions:
            kwargs["dimensions"] = dimensions
        return kwargs

    def _authority_query(self, metric: str, dimensions: Mapping[str, Any]) -> Any:
        fn = getattr(self.data_api, "query", None)
        if not callable(fn):
            raise FeatureAdapterError("feature authority unavailable")
        try:
            result = fn(metric, **self._call_kwargs(
                fn, tenant_id=self.tenant_id, env=self.env, dimensions=dimensions))
        except Exception as exc:
            raise FeatureAdapterError("feature authority unavailable") from exc
        if inspect.isawaitable(result):
            _close_awaitable(result)
            raise FeatureAdapterError("feature authority unavailable")
        return result

    def _extract_value(self, result: Any, metric: str) -> float:
        """Validate the narrow scalar/one-row Data API response schema."""
        if not isinstance(result, Mapping):
            raise ValueError
        required = {"schema_version", "metric", "tenant_id", "env", "value"}
        if set(result) != required:
            raise ValueError
        if result["schema_version"] not in (_SCHEMA_VERSION, "v1"):
            raise ValueError
        if result["metric"] != metric:
            raise ValueError
        if result["tenant_id"] != self.tenant_id or result["env"] != self.env:
            raise ValueError
        return _finite(result["value"])

    def _read_cache(self, key: str, selected: tuple[str, ...]) -> dict[str, float] | None:
        if self.redis_client is None:
            return None
        get = getattr(self.redis_client, "get", None)
        if not callable(get):
            return None
        try:
            raw = get(key)
            if inspect.isawaitable(raw):
                _close_awaitable(raw)
                return None
            if raw is None:
                return None
            if isinstance(raw, (bytes, bytearray)):
                raw = bytes(raw).decode("utf-8")
            payload = json.loads(raw) if isinstance(raw, str) else raw
            if not isinstance(payload, Mapping):
                return None
            if payload.get("schema_version") not in (_SCHEMA_VERSION, "v1"):
                return None
            if payload.get("scope_digest") != self._scope_digest:
                return None
            values = payload.get("features")
            if not isinstance(values, Mapping) or set(values) != set(selected):
                return None
            return {metric: _finite(values[metric]) for metric in selected}
        except Exception:
            # Corrupt/unavailable hot data is equivalent to a cache miss.
            return None

    def _write_cache(self, key: str, values: Mapping[str, float]) -> None:
        if self.redis_client is None:
            return
        setter = getattr(self.redis_client, "set", None)
        if not callable(setter):
            return
        payload = json.dumps({"schema_version": _SCHEMA_VERSION,
                              "scope_digest": self._scope_digest,
                              "features": dict(sorted(values.items()))},
                             sort_keys=True, separators=(",", ":"),
                             allow_nan=False)
        try:
            result = setter(key, payload, ex=self.cache_ttl_seconds)
            if inspect.isawaitable(result):
                _close_awaitable(result)
        except Exception:
            # The authority result remains valid if cache write is unavailable.
            return

    def features(self, context: Mapping[str, Any]) -> Mapping[str, float]:
        try:
            selected, dimensions = self._request(context)
            key = self._key(selected, dimensions)
            cached = self._read_cache(key, selected)
            if cached is not None:
                return dict(sorted(cached.items()))
            values = {
                metric: self._extract_value(self._authority_query(metric, dimensions), metric)
                for metric in selected
            }
            self._write_cache(key, values)
            return dict(sorted(values.items()))
        except FeatureAdapterError:
            raise
        except Exception as exc:
            # Do not expose authority/tenant/metric details to pipeline reports.
            raise FeatureAdapterError("feature authority unavailable") from exc

    async def features_async(self, context: Mapping[str, Any]) -> Mapping[str, float]:
        """Explicit async seam for an async Data API; no event-loop gymnastics."""
        try:
            selected, dimensions = self._request(context)
            key = self._key(selected, dimensions)
            cached = await self._read_cache_async(key, selected)
            if cached is not None:
                return dict(sorted(cached.items()))
            values: dict[str, float] = {}
            for metric in selected:
                values[metric] = self._extract_value(
                    await self._authority_query_async(metric, dimensions), metric)
            await self._write_cache_async(key, values)
            return dict(sorted(values.items()))
        except FeatureAdapterError:
            raise
        except Exception as exc:
            raise FeatureAdapterError("feature authority unavailable") from exc

    async def _authority_query_async(self, metric: str, dimensions: Mapping[str, Any]) -> Any:
        fn = (getattr(self.data_api, "aquery", None) or
              getattr(self.data_api, "query_async", None) or
              getattr(self.data_api, "query", None))
        if not callable(fn):
            raise FeatureAdapterError("feature authority unavailable")
        try:
            result = fn(metric, **self._call_kwargs(
                fn, tenant_id=self.tenant_id, env=self.env, dimensions=dimensions))
            if inspect.isawaitable(result):
                result = await result
            return result
        except Exception as exc:
            raise FeatureAdapterError("feature authority unavailable") from exc

    async def _write_cache_async(self, key: str, values: Mapping[str, float]) -> None:
        if self.redis_client is None:
            return
        setter = getattr(self.redis_client, "set", None)
        if not callable(setter):
            return
        payload = json.dumps({"schema_version": _SCHEMA_VERSION,
                              "scope_digest": self._scope_digest,
                              "features": dict(sorted(values.items()))},
                             sort_keys=True, separators=(",", ":"),
                             allow_nan=False)
        try:
            result = setter(key, payload, ex=self.cache_ttl_seconds)
            if inspect.isawaitable(result):
                await result
        except Exception:
            return

    async def _read_cache_async(self, key: str,
                                selected: tuple[str, ...]) -> dict[str, float] | None:
        # Async Redis is optional; a sync Redis client remains a valid best
        # effort cache in this seam and is never awaited.
        if self.redis_client is None:
            return None
        get = getattr(self.redis_client, "get", None)
        if not callable(get):
            return None
        try:
            raw = get(key)
            if inspect.isawaitable(raw):
                raw = await raw
            if raw is None:
                return None
            if isinstance(raw, (bytes, bytearray)):
                raw = bytes(raw).decode("utf-8")
            payload = json.loads(raw) if isinstance(raw, str) else raw
            if (not isinstance(payload, Mapping) or
                    payload.get("schema_version") not in (_SCHEMA_VERSION, "v1") or
                    payload.get("scope_digest") != self._scope_digest):
                return None
            values = payload.get("features")
            if not isinstance(values, Mapping) or set(values) != set(selected):
                return None
            return {metric: _finite(values[metric]) for metric in selected}
        except Exception:
            return None


# Short aliases make the adapter discoverable without creating alternate
# implementations or contracts.
RedisSignalFeatureAdapter = RedisDataAPISignalFeatureAdapter
RedisDataAPISignalAdapter = RedisDataAPISignalFeatureAdapter


__all__ = [
    "RedisDataAPISignalFeatureAdapter", "RedisSignalFeatureAdapter",
    "RedisDataAPISignalAdapter",
]
