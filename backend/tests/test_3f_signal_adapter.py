"""3F Signal Redis/Data API adapter contract tests.

These tests use in-process fakes only.  They intentionally do not start Redis
or Doris; the production seam is the injected Redis client and Data API
authority.
"""

import math
import asyncio

import pytest

from agent.intelligence.policy.bandit import FeatureAdapterError
from agent.intelligence.policy.signal_adapter import (
    RedisDataAPISignalFeatureAdapter,
)


class FakeRedis:
    def __init__(self, initial=None, *, fail_get=False, fail_set=False):
        self.values = dict(initial or {})
        self.fail_get = fail_get
        self.fail_set = fail_set
        self.calls = []

    def get(self, key):
        self.calls.append(("get", key))
        if self.fail_get:
            raise RuntimeError("redis unavailable")
        return self.values.get(key)

    def set(self, key, value, *, ex=None):
        self.calls.append(("set", key, value, ex))
        if self.fail_set:
            raise RuntimeError("redis unavailable")
        self.values[key] = value
        return True


class FakeAuthority:
    def __init__(self, values, *, fail=False):
        self.values = dict(values)
        self.fail = fail
        self.calls = []

    def query(self, metric, *, tenant_id, env, limit=1, **kwargs):
        self.calls.append((metric, tenant_id, env, limit, kwargs))
        if self.fail:
            raise RuntimeError("doris credentials must not leak")
        return {"schema_version": "v1", "metric": metric,
                "value": self.values[metric], "tenant_id": tenant_id, "env": env}


def _adapter(redis=None, authority=None, *, metrics=("gmv", "cost"), ttl=17):
    return RedisDataAPISignalFeatureAdapter(
        tenant_id="tenant-secret",
        env="sim",
        metrics=metrics,
        redis_client=redis or FakeRedis(),
        data_api=authority or FakeAuthority({name: i + 1 for i, name in enumerate(metrics)}),
        cache_ttl_seconds=ttl,
    )


def test_cold_authority_result_is_finite_and_written_as_minimal_snapshot():
    redis = FakeRedis()
    authority = FakeAuthority({"gmv": 3.5, "cost": 1.0})
    adapter = _adapter(redis, authority)

    assert adapter.features({}) == {"cost": 1.0, "gmv": 3.5}
    kind, key, payload, ttl = redis.calls[-1]
    assert kind == "set" and ttl == 17
    assert "tenant-secret" not in key
    assert "gmv" not in key
    assert "tenant-secret" not in payload
    assert "cost" in payload and "gmv" in payload
    assert len(authority.calls) == 2


def test_valid_hot_snapshot_avoids_authority_and_scope_is_checked():
    redis = FakeRedis()
    authority = FakeAuthority({"gmv": 3.5, "cost": 1.0})
    adapter = _adapter(redis, authority)
    adapter.features({})
    authority.calls.clear()

    assert adapter.features({}) == {"cost": 1.0, "gmv": 3.5}
    assert authority.calls == []
    with pytest.raises(FeatureAdapterError):
        adapter.features({"tenant_id": "other-tenant"})


def test_corrupt_or_unavailable_cache_falls_back_to_authority():
    authority = FakeAuthority({"gmv": 3.5, "cost": 1.0})
    redis = FakeRedis({"placeholder": b"not the adapter snapshot"}, fail_get=True)
    adapter = _adapter(redis, authority)
    assert adapter.features({}) == {"cost": 1.0, "gmv": 3.5}
    assert len(authority.calls) == 2


def test_cache_write_failure_does_not_mask_cold_success():
    redis = FakeRedis(fail_set=True)
    assert _adapter(redis).features({}) == {"cost": 2, "gmv": 1}


def test_allowlist_and_finite_validation_fail_closed_without_leaking_input():
    authority = FakeAuthority({"gmv": math.nan, "cost": 1.0})
    adapter = _adapter(authority=authority)
    with pytest.raises(FeatureAdapterError, match="feature request metric is not allowed"):
        adapter.features({"metrics": ["gmv", "unregistered-secret-metric"]})
    with pytest.raises(FeatureAdapterError, match="feature authority unavailable"):
        adapter.features({})


def test_authority_scope_mismatch_is_rejected():
    class WrongScope(FakeAuthority):
        def query(self, metric, *, tenant_id, env, limit=1, **kwargs):
            return {"schema_version": "v1", "metric": metric, "value": 1.0,
                    "tenant_id": "other", "env": env}

    with pytest.raises(FeatureAdapterError, match="feature authority unavailable"):
        _adapter(authority=WrongScope({"gmv": 1.0, "cost": 1.0})).features({})


def test_async_only_authority_has_explicit_async_seam_and_sync_fail_closed():
    class AsyncAuthority:
        async def aquery(self, metric, *, tenant_id, env, limit=1, **kwargs):
            return {"schema_version": "v1", "metric": metric, "value": 2.0,
                    "tenant_id": tenant_id, "env": env}

    adapter = _adapter(authority=AsyncAuthority())
    with pytest.raises(FeatureAdapterError):
        adapter.features({})
    assert asyncio.run(adapter.features_async({})) == {"cost": 2.0, "gmv": 2.0}


def test_authority_exception_is_sanitized():
    class LeakyAuthority:
        def query(self, *args, **kwargs):
            raise FeatureAdapterError("authorization=top-secret")

    with pytest.raises(FeatureAdapterError, match="feature authority unavailable") as exc:
        _adapter(authority=LeakyAuthority()).features({})
    assert "top-secret" not in str(exc.value)


@pytest.mark.parametrize(
    "receipt",
    [
        {"schema_version": "v1", "metric": "gmv", "value": 1.0,
         "tenant_id": "tenant-secret"},  # missing env
        {"schema_version": "v1", "metric": "other", "value": 1.0,
         "tenant_id": "tenant-secret", "env": "sim"},  # metric mismatch
        {"schema_version": "v1", "metric": "gmv", "value": 1.0,
         "tenant_id": "tenant-secret", "env": "sim", "extra": "reject"},
    ],
)
def test_cold_receipt_requires_exact_scoped_schema(receipt):
    class ReceiptAuthority:
        def __init__(self):
            self.calls = 0

        def query(self, metric, *, tenant_id, env, limit=1):
            self.calls += 1
            return receipt

    authority = ReceiptAuthority()
    with pytest.raises(FeatureAdapterError, match="feature authority unavailable"):
        _adapter(authority=authority, metrics=("gmv",)).features({})
    assert authority.calls == 1


def test_authority_without_scope_signature_is_rejected_before_call():
    class UnscopedAuthority:
        def __init__(self):
            self.calls = 0

        def query(self, metric, *, limit=1):
            self.calls += 1
            return {"schema_version": "v1", "metric": metric, "value": 1.0,
                    "tenant_id": "tenant-secret", "env": "sim"}

    authority = UnscopedAuthority()
    with pytest.raises(FeatureAdapterError, match="feature authority unavailable"):
        _adapter(authority=authority, metrics=("gmv",)).features({})
    assert authority.calls == 0


@pytest.mark.parametrize(
    "dimensions",
    [
        {"sql": "select * from secrets"},
        {"safe": {"credential": "top-secret"}},
        {"safe": "https://internal.example/token"},
        {"safe": "token=top-secret"},
    ],
)
def test_dimensions_reject_query_or_credential_shaped_payload_without_authority_call(dimensions):
    authority = FakeAuthority({"gmv": 1.0})
    with pytest.raises(FeatureAdapterError, match="feature request invalid"):
        _adapter(authority=authority, metrics=("gmv",)).features({"dimensions": dimensions})
    assert authority.calls == []


def test_nonempty_dimensions_require_authority_dimensions_parameter():
    class NoDimensionsAuthority:
        def __init__(self):
            self.calls = 0

        def query(self, metric, *, tenant_id, env, limit=1):
            self.calls += 1
            return {"schema_version": "v1", "metric": metric, "value": 1.0,
                    "tenant_id": tenant_id, "env": env}

    authority = NoDimensionsAuthority()
    with pytest.raises(FeatureAdapterError, match="feature authority unavailable"):
        _adapter(authority=authority, metrics=("gmv",)).features(
            {"dimensions": {"channel": "organic"}})
    assert authority.calls == 0
