"""4F tests-first contract for buyer commerce signals.

These tests exercise the ORDER-owned ``analytics_events`` authority.  They
intentionally do not mock a bus or invent a second persistence store.
"""
from __future__ import annotations

from datetime import datetime, timezone

import pytest
from sqlalchemy import select

from thor.domain.models import PLATFORM_TENANT_SLUG, Tenant
from MAPstore.backend.domain.commerce_order_models import AnalyticsEvent
from MAPstore.services.shop_order.commerce_signal import (
    CommerceSignalError,
    build_commerce_signal,
)
from MAPstore.services.shop_order.api import _commit_signal
from MAPstore.services.shop_order.erp_internal_api import analytics_signals
from sqlalchemy.exc import IntegrityError


def test_signal_contract_is_versioned_and_minimizes_payload():
    signal = build_commerce_signal(
        tenant_id="tenant-a", event="compare", session_id="sid",
        meta={"product_id": "p-1", "compare_product_ids": ["p-1", "p-2"]},
        consent="granted", locale="ar-EG", occurred_at=datetime.now(timezone.utc),
        idempotency_key="evt-1",
    )
    assert signal.schema_version == 1
    assert signal.event_version == 1
    assert signal.actor_scope == "anonymous"
    assert signal.env
    assert signal.context["locale"] == "ar-EG"
    assert signal.payload["compare_product_ids"] == ["p-1", "p-2"]


@pytest.mark.parametrize("event", ["search", "compare", "add_to_cart", "return_reason"])
def test_signal_allowlist(event):
    signal = build_commerce_signal(
        tenant_id="tenant-a", event=event, session_id="sid", meta={},
        consent="unknown", idempotency_key=f"{event}-1",
    )
    assert signal.event == event


def test_signal_rejects_unknown_or_sensitive_fields():
    with pytest.raises(CommerceSignalError, match="allowlist"):
        build_commerce_signal(tenant_id="tenant-a", event="recommendation",
                              session_id="sid", meta={}, consent="granted",
                              idempotency_key="x")
    with pytest.raises(CommerceSignalError, match="sensitive"):
        build_commerce_signal(tenant_id="tenant-a", event="search",
                              session_id="sid", meta={"email": "a@b.test"},
                              consent="granted", idempotency_key="x")


def test_signal_single_value_fields_are_scalar_bounded_and_normalized():
    signal = build_commerce_signal(
        tenant_id="tenant-a", event="product_view", meta={
            "product_id": 123, "order_id": 456, "category_id": 789,
            "variant_id": 101, "placement": "hero",
        }, consent="granted", idempotency_key="scalar-1")
    assert signal.payload["product_id"] == "123"
    assert signal.payload["order_id"] == "456"
    assert signal.payload["category_id"] == "789"
    assert signal.payload["variant_id"] == "101"
    assert signal.payload["placement"] == "hero"

    for key, value in (("product_id", {"id": "p"}),
                       ("order_id", ["o"]), ("category_id", [1]),
                       ("variant_id", {"id": "v"}),
                       ("placement", {"slot": "hero"})):
        with pytest.raises(CommerceSignalError, match="scalar"):
            build_commerce_signal(
                tenant_id="tenant-a", event="product_view",
                meta={key: value}, consent="granted",
                idempotency_key=f"bad-{key}")

    with pytest.raises(CommerceSignalError, match="maximum length"):
        build_commerce_signal(
            tenant_id="tenant-a", event="product_view",
            meta={"product_id": "p" * 37}, consent="granted",
            idempotency_key="too-long-product")


def test_denied_consent_is_closed():
    with pytest.raises(CommerceSignalError, match="consent"):
        build_commerce_signal(tenant_id="tenant-a", event="search",
                              session_id="sid", meta={}, consent="denied",
                              idempotency_key="x")


async def _ensure_platform(db_session):
    row = await db_session.scalar(select(Tenant).where(
        Tenant.slug == PLATFORM_TENANT_SLUG))
    if row is None:
        row = Tenant(name="平台自营", slug=PLATFORM_TENANT_SLUG,
                     plan="enterprise")
        db_session.add(row)
        await db_session.commit()
    return row


@pytest.mark.asyncio
async def test_track_persists_signal_contract_and_replays_idempotently(client,
                                                                       db_session):
    await _ensure_platform(db_session)
    body = {
        "event": "search", "session_id": "signal-sid",
        "meta": {"query": "杯", "results_count": 0},
        "consent": "granted", "idempotency_key": "signal-replay-1",
        "source_version": "shopfront:test-v1", "event_version": 1,
    }
    first = await client.post("/v1/shop/track", json=body,
                              headers={"Accept-Language": "ar-EG"})
    second = await client.post("/v1/shop/track", json=body,
                               headers={"Accept-Language": "ar-EG"})
    assert first.status_code == second.status_code == 204
    rows = (await db_session.scalars(select(AnalyticsEvent).where(
        AnalyticsEvent.idempotency_key == "signal-replay-1"))).all()
    assert len(rows) == 1
    row = rows[0]
    assert (row.tenant_id and row.env and row.actor_scope == "anonymous")
    assert row.locale == "ar-EG"
    assert row.schema_version == 1 and row.event_version == 1
    assert row.consent == "granted"
    assert row.meta["query"] == "杯"


@pytest.mark.asyncio
async def test_track_top_level_ids_override_same_named_meta(client, db_session):
    await _ensure_platform(db_session)
    response = await client.post("/v1/shop/track", json={
        "event": "product_view", "product_id": "top-level-product",
        "consent": "granted", "idempotency_key": "top-level-id-1",
        "meta": {"product_id": "shadowed-meta-product"},
    })
    assert response.status_code == 204
    row = await db_session.scalar(select(AnalyticsEvent).where(
        AnalyticsEvent.idempotency_key == "top-level-id-1"))
    assert row.meta["product_id"] == "top-level-product"


@pytest.mark.asyncio
async def test_track_denied_consent_does_not_persist(client, db_session):
    await _ensure_platform(db_session)
    response = await client.post("/v1/shop/track", json={
        "event": "search", "session_id": "denied-sid", "consent": "denied",
        "idempotency_key": "denied-1", "meta": {"query": "private"},
    })
    assert response.status_code == 204
    assert await db_session.scalar(select(AnalyticsEvent).where(
        AnalyticsEvent.idempotency_key == "denied-1")) is None


@pytest.mark.asyncio
async def test_public_signal_cannot_claim_scope_or_time(client, db_session):
    await _ensure_platform(db_session)
    response = await client.post("/v1/shop/track", json={
        "event": "product_view", "session_id": "claimed-sid",
        "consent": "granted", "idempotency_key": "claimed-1",
        "actor_scope": "member", "occurred_at": "2000-01-01T00:00:00Z",
        "source_version": "attacker:v99", "schema_version": 99,
    })
    assert response.status_code == 204
    row = await db_session.scalar(select(AnalyticsEvent).where(
        AnalyticsEvent.idempotency_key == "claimed-1"))
    assert row.actor_scope == "anonymous"
    assert row.source_version == "shopfront:track-v1"
    assert row.schema_version == 1 and row.event_version == 1
    assert row.occurred_at.year >= 2026


@pytest.mark.asyncio
async def test_unknown_consent_with_intent_is_rejected(client, db_session):
    await _ensure_platform(db_session)
    response = await client.post("/v1/shop/track", json={
        "event": "search", "consent": "unknown", "idempotency_key": "unknown-1",
        "meta": {"query": "private"},
    })
    assert response.status_code == 400
    assert await db_session.scalar(select(AnalyticsEvent).where(
        AnalyticsEvent.idempotency_key == "unknown-1")) is None


@pytest.mark.asyncio
async def test_keyed_insert_race_replays_only_identical_payload():
    signal = build_commerce_signal(tenant_id="tenant-a", event="search",
                                   meta={"query": "cup"}, consent="granted",
                                   idempotency_key="race-1")
    same = AnalyticsEvent(tenant_id="tenant-a", event="search",
                          signal_fingerprint=signal.fingerprint,
                          idempotency_key="race-1")

    class Db:
        def __init__(self, row):
            self.row, self.rolled_back = row, False

        async def commit(self):
            raise IntegrityError("insert", {}, Exception("duplicate"))

        async def rollback(self):
            self.rolled_back = True

        async def scalar(self, _query):
            return self.row

    assert await _commit_signal(Db(same), signal) is False

    different = AnalyticsEvent(tenant_id="tenant-a", event="search",
                               signal_fingerprint="different", idempotency_key="race-1")
    with pytest.raises(Exception, match="different signal"):
        await _commit_signal(Db(different), signal)


@pytest.mark.asyncio
async def test_signal_read_is_tenant_and_env_scoped():
    row = AnalyticsEvent(id="sig-1", tenant_id="tenant-a", env="prod",
                         source="shopfront", event="search", meta={"query": "cup"},
                         context={"locale": "en-US"}, locale="en-US",
                         actor_scope="anonymous", consent="granted",
                         source_version="shopfront:track-v1")

    class ScalarRows:
        def all(self):
            return [row]

    class Db:
        def __init__(self):
            self.query = None

        async def scalars(self, query):
            self.query = query
            return ScalarRows()

    db = Db()
    result = await analytics_signals(tenant_id="tenant-a", env="prod",
                                     event="search", since="", limit=100, db=db)
    assert result["tenant_id"] == "tenant-a"
    assert result["signals"][0]["payload"] == {"query": "cup"}
    compiled = str(db.query)
    assert "analytics_events.tenant_id" in compiled
    assert "analytics_events.env" in compiled
    assert "analytics_events.source" in compiled
