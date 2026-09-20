"""Focused T15 exception signal contract tests."""
from __future__ import annotations

import json
import logging
from concurrent.futures import ThreadPoolExecutor

import pytest

from thor_platform.observability.shop_t15_signals import (
    SIGNAL_KINDS,
    T15_AUDIT_WRITE_FAILURE_METRIC,
    T15_METRIC_NAME,
    T15_SIGNAL_SCHEMA,
    T15ExceptionEmitter,
    T15SignalError,
    _BoundedTTLDedupeCache,
    InProcessCounterSink,
    emit_t15_exception,
    make_erp_audit_writer,
    t15_emitter_scope,
)


def _counter_total(sink: InProcessCounterSink) -> int:
    return sum(sink.snapshot().values())


def test_all_supported_exception_kinds_have_safe_contract(caplog):
    sink = InProcessCounterSink()
    audit: list[dict] = []
    emitter = T15ExceptionEmitter(counters=sink, audit_writer=audit.append)
    with caplog.at_level(logging.ERROR, logger="shop.t15.exceptions"):
        emissions = [emitter.emit(kind, request_id=f"req-{index}",
                                   correlation_id="corr-1",
                                   tenant_id="tenant-a", merchant_id="merchant-a",
                                   market="US")
                     for index, kind in enumerate(SIGNAL_KINDS)]

    assert all(not item.duplicate for item in emissions)
    assert {item.signal.error_code for item in emissions} == {
        "search_error", "shipping_quote_failed", "tax_quote_failed",
        "storefront_publish_failed", "storefront_publish_conflict",
        "payment_status_unknown",
    }
    assert _counter_total(sink) == len(SIGNAL_KINDS)
    assert len(audit) == len(SIGNAL_KINDS)
    logged = [json.loads(record.message) for record in caplog.records]
    assert all(item["schema"] == T15_SIGNAL_SCHEMA for item in logged)
    assert all(item["request_id"].startswith("req-") for item in logged)
    assert all(item["correlation_id"] == "corr-1" for item in logged)
    assert all(item["market"] == "US" for item in logged)


def test_duplicate_retry_emits_one_log_metric_and_audit(caplog):
    sink = InProcessCounterSink()
    audit: list[dict] = []
    emitter = T15ExceptionEmitter(counters=sink, audit_writer=audit.append)
    with caplog.at_level(logging.ERROR, logger="shop.t15.exceptions"):
        first = emitter.emit("payment_status_unknown", request_id="req-pay",
                             dedupe_key="payment-event-1")
        second = emitter.emit("payment_status_unknown", request_id="req-pay",
                              dedupe_key="payment-event-1")

    assert first.duplicate is False
    assert second.duplicate is True
    business_counts = [
        count for (name, _tags), count in sink.snapshot().items()
        if name == T15_METRIC_NAME
    ]
    assert business_counts == [1]
    assert len(audit) == 1
    assert len(caplog.records) == 1
    assert audit[0]["dedupe_digest"] == first.signal.dedupe_digest


def test_duplicate_key_can_emit_again_after_configured_ttl(caplog):
    now = [100.0]
    sink = InProcessCounterSink()
    emitter = T15ExceptionEmitter(counters=sink, dedupe_ttl_seconds=5,
                                   clock=lambda: now[0])
    with caplog.at_level(logging.ERROR, logger="shop.t15.exceptions"):
        first = emitter.emit("payment_status_unknown", dedupe_key="ttl-key")
        now[0] += 4.999
        duplicate = emitter.emit("payment_status_unknown", dedupe_key="ttl-key")
        now[0] += 0.001
        after_expiry = emitter.emit("payment_status_unknown", dedupe_key="ttl-key")

    assert first.duplicate is False
    assert duplicate.duplicate is True
    assert after_expiry.duplicate is False
    assert _counter_total(sink) == 2
    assert len(caplog.records) == 2


def test_capacity_evicts_oldest_entry_deterministically():
    cache = _BoundedTTLDedupeCache(max_entries=2, ttl_seconds=60,
                                   clock=lambda: 0.0)
    assert cache.claim("a") is True
    assert cache.claim("b") is True
    assert cache.claim("c") is True
    assert cache.size == 2
    assert cache.claim("b") is False
    assert cache.claim("a") is True


def test_concurrent_same_key_claims_emit_exactly_once():
    sink = InProcessCounterSink()
    emitter = T15ExceptionEmitter(counters=sink, dedupe_max_entries=32)

    def emit_once(_index: int):
        return emitter.emit("search_error", request_id="req-concurrent",
                            dedupe_key="concurrent-key")

    with ThreadPoolExecutor(max_workers=32) as pool:
        results = list(pool.map(emit_once, range(128)))

    assert sum(not result.duplicate for result in results) == 1
    assert sum(result.duplicate for result in results) == 127
    assert _counter_total(sink) == 1


def test_million_unique_claims_keep_cache_bounded():
    cache = _BoundedTTLDedupeCache(max_entries=128, ttl_seconds=60,
                                   clock=lambda: 0.0)
    for index in range(1_000_000):
        assert cache.claim(f"event-{index}") is True
    assert cache.size == 128


def test_expired_entries_are_explicitly_cleaned_and_reusable():
    now = [0.0]
    cache = _BoundedTTLDedupeCache(max_entries=4, ttl_seconds=10,
                                   clock=lambda: now[0])
    assert cache.claim("first") is True
    assert cache.claim("second") is True
    now[0] = 10.0
    assert cache.purge_expired() == 2
    assert cache.size == 0
    assert cache.claim("first") is True


def test_dedupe_limits_are_configurable_from_environment(monkeypatch):
    monkeypatch.setenv("T15_DEDUPE_MAX_ENTRIES", "7")
    monkeypatch.setenv("T15_DEDUPE_TTL_SECONDS", "12.5")
    emitter = T15ExceptionEmitter()
    assert emitter._dedupe_cache.max_entries == 7
    assert emitter._dedupe_cache.ttl_seconds == 12.5


def test_request_retry_without_key_is_idempotent_and_correlation_falls_back():
    sink = InProcessCounterSink()
    emitter = T15ExceptionEmitter(counters=sink)
    first = emitter.emit("search_error", request_id="req-search")
    second = emitter.emit("search_error", request_id="req-search")
    assert first.signal.correlation_id == "req-search"
    assert second.duplicate is True
    assert _counter_total(sink) == 1


def test_identifiers_are_fail_closed_and_bounded():
    emitter = T15ExceptionEmitter()
    result = emitter.emit(
        "shipping_quote_failure", request_id="req-quote",
        correlation_id="user@example.com?password=secret",
        tenant_id="tenant-a", merchant_id="../../private/credential",
        dedupe_key="retry-1")
    event = result.signal.as_dict()
    assert event["request_id"] == "req-quote"
    assert event["correlation_id"] == "req-quote"
    assert event["tenant_id"] == "tenant-a"
    assert "merchant_id" not in event
    assert "password" not in json.dumps(event)


def test_signal_does_not_accept_payload_or_free_form_error_detail():
    emitter = T15ExceptionEmitter()
    event = emitter.emit("storefront_publish_failure", request_id="req-pub").signal.as_dict()
    assert set(event) <= {
        "schema", "kind", "operation", "error_code", "request_id",
        "correlation_id", "tenant_id", "merchant_id", "market", "dedupe_digest",
    }
    assert event["error_code"] == "storefront_publish_failed"


def test_unknown_signal_kind_fails_closed():
    with pytest.raises(T15SignalError, match="unknown T15 signal kind"):
        T15ExceptionEmitter().emit("provider_payload_error", request_id="req-1")


def test_metric_tags_are_low_cardinality_and_internal():
    sink = InProcessCounterSink()
    emitter = T15ExceptionEmitter(counters=sink)
    emitter.emit("tax_quote_failure", request_id="req-tax", tenant_id="tenant-a",
                 merchant_id="merchant-a")
    keys = sink.snapshot()
    assert len(keys) == 1
    (name, tags), = keys
    assert name == T15_METRIC_NAME
    assert dict(tags) == {"error_code": "tax_quote_failed",
                          "operation": "tax_quote"}


def test_existing_erp_audit_writer_receives_only_safe_event():
    calls: list[dict] = []

    def record_audit(db, auth, **kwargs):
        calls.append({"db": db, "auth": auth, **kwargs})

    emitter = T15ExceptionEmitter(
        audit_writer=make_erp_audit_writer(record_audit, "db", "auth"))
    emitter.emit("storefront_publish_conflict", request_id="req-pub",
                 tenant_id="tenant-a", merchant_id="merchant-a")
    assert len(calls) == 1
    assert calls[0]["action"] == "t15.exception.storefront_publish_conflict"
    assert calls[0]["entity_type"] == "observability"
    assert calls[0]["metadata"]["tenant_id"] == "tenant-a"
    assert "merchant_id" in calls[0]["metadata"]
    assert "db" not in calls[0]["metadata"]


def test_request_scope_routes_default_wrapper_to_erp_audit_writer():
    calls: list[dict] = []

    def record_audit(db, auth, **kwargs):
        calls.append({"db": db, "auth": auth, **kwargs})

    scoped = T15ExceptionEmitter(
        audit_writer=make_erp_audit_writer(record_audit, "db", "auth"))
    with t15_emitter_scope(scoped):
        result = emit_t15_exception(
            "storefront_publish_failure", request_id="req-scoped",
            tenant_id="tenant-a", merchant_id="merchant-a")

    assert result.duplicate is False
    assert len(calls) == 1
    assert calls[0]["action"] == "t15.exception.storefront_publish_failed"
    assert calls[0]["metadata"]["request_id"] == "req-scoped"


def test_audit_writer_failure_is_observable_without_breaking_signal(caplog):
    sink = InProcessCounterSink()

    def broken_writer(_event):
        raise RuntimeError("provider_token=must-not-log")

    emitter = T15ExceptionEmitter(counters=sink, audit_writer=broken_writer)
    with caplog.at_level(logging.ERROR, logger="shop.t15.exceptions"):
        result = emitter.emit("payment_status_unknown", request_id="req-degraded")

    assert result.duplicate is False
    business_counts = [
        count for (name, _tags), count in sink.snapshot().items()
        if name == T15_METRIC_NAME
    ]
    assert business_counts == [1]
    audit_failures = [
        count for (name, _tags), count in sink.snapshot().items()
        if name == T15_AUDIT_WRITE_FAILURE_METRIC
    ]
    assert audit_failures == [1]
    assert any("t15 audit persistence degraded" in record.message
               for record in caplog.records)
    assert all("provider_token" not in record.message
               for record in caplog.records)
