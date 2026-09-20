"""YunExpress ERP boundary: safe probes and real-number-only booking."""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException
from sqlalchemy import select

from MAPstore.backend.domain.erp_models import (
    ErpCarrier, ErpFulfillmentBatch, ErpFulfillmentItem,
)
from MAPstore.backend.domain.fulfillment_saga_models import (
    ErpFulfillmentSaga,
    ErpYunExpressBookingReceipt,
)
from MAPstore.runtime.auth import AuthContext
from MAPstore.services.shop_erp import yunexpress_integration as integration


pytestmark = pytest.mark.asyncio


class _ProbeClient:
    def __init__(self):
        self.probed = 0
        self.booked = 0

    async def countries(self):
        self.probed += 1
        return {"success": True, "data": [{"name": "US"}],
                "token": "must-not-escape"}

    async def products_for_country(self, country):
        assert country == "US"
        return {"detail": [{"product_code": "YT-TEST", "product_name": "Sandbox"}]}

    async def products(self):
        return {"result": {"list": [{"product_code": "YUN-TEST",
                                      "name": "Sandbox",
                                      "secret": "hidden"}]}}

    async def create_order(self, reference, payload):
        self.booked += 1
        assert reference == "order-1"
        assert payload["service_product_code"] == "YUN-TEST"
        return {"data": {"trackingNo": "YT-REAL-1", "secret": "hidden"}}


async def test_probe_is_secret_free_and_never_books(monkeypatch):
    from thor_platform.config import settings

    monkeypatch.setattr(settings, "YUNEXPRESS_APP_ID", "app-id")
    monkeypatch.setattr(settings, "YUNEXPRESS_APP_SECRET", "app-secret")
    monkeypatch.setattr(settings, "YUNEXPRESS_SOURCE_KEY", "source-key")
    fake = _ProbeClient()
    async def get_fake():
        return fake
    monkeypatch.setattr(integration, "_new_client", get_fake)

    report = await integration.probe_yunexpress()
    payload = report.as_dict()

    assert payload == {
        "provider": "yunexpress", "ok": True, "configured": True,
        "client_available": True, "status": "ready", "read_only": True,
    }
    assert "token" not in payload and "secret" not in payload
    assert fake.probed == 1
    assert fake.booked == 0


async def test_probe_fails_closed_when_destination_catalog_is_unavailable(monkeypatch):
    from thor_platform.config import settings

    monkeypatch.setattr(settings, "YUNEXPRESS_APP_ID", "app-id")
    monkeypatch.setattr(settings, "YUNEXPRESS_APP_SECRET", "app-secret")
    monkeypatch.setattr(settings, "YUNEXPRESS_SOURCE_KEY", "source-key")

    class CatalogDownClient:
        async def countries(self):
            return {"success": True, "data": [{"country_code": "US"}]}

        async def products_for_country(self, country):
            assert country == "US"
            raise RuntimeError("provider 404")

    async def get_fake():
        return CatalogDownClient()

    monkeypatch.setattr(integration, "_new_client", get_fake)
    report = await integration.probe_yunexpress()
    assert report.ok is False
    assert report.status == "catalog_unavailable"


async def test_probe_http_contract_is_secret_free(monkeypatch):
    from MAPstore.services.shop_erp import yunexpress_api

    async def fake_probe():
        return integration.YunExpressProbe(True, True, True, "ready")

    monkeypatch.setattr(yunexpress_api, "probe_yunexpress", fake_probe)
    response = await yunexpress_api.yunexpress_readiness()
    assert response.status_code == 200
    assert b"source_key" not in response.body
    assert b"secret" not in response.body
    assert b'"status":"ready"' in response.body


async def test_waybill_requires_provider_tracking_number(monkeypatch):
    fake = _ProbeClient()
    async def get_fake():
        return fake
    monkeypatch.setattr(integration, "_new_client", get_fake)
    result = await integration.create_yunexpress_waybill(
        order={"id": "order-1"}, items=[], service_code="YUN-TEST",
        idempotency_key="fulfillment:batch-1:order-1")
    assert result == "YT-REAL-1"

    class EmptyClient:
        async def create_order(self, reference, payload):
            return {"ok": True}

    async def get_empty():
        return EmptyClient()
    monkeypatch.setattr(integration, "_new_client", get_empty)
    with pytest.raises(RuntimeError, match="did not include tracking"):
        await integration.create_yunexpress_waybill(
            order={"id": "order-1"}, items=[], service_code="YUN-TEST",
            idempotency_key="fulfillment:batch-1:order-1")


async def test_product_catalog_is_allow_listed(monkeypatch):
    from thor_platform.config import settings

    monkeypatch.setattr(settings, "YUNEXPRESS_APP_ID", "app-id")
    monkeypatch.setattr(settings, "YUNEXPRESS_APP_SECRET", "app-secret")
    monkeypatch.setattr(settings, "YUNEXPRESS_SOURCE_KEY", "source-key")
    fake = _ProbeClient()

    async def get_fake():
        return fake
    monkeypatch.setattr(integration, "_new_client", get_fake)
    assert await integration.list_yunexpress_products() == [
        {"code": "YUN-TEST", "name": "Sandbox"}]


async def test_product_catalog_accepts_real_sandbox_detail_envelope(monkeypatch):
    """The live sandbox wraps its product rows in ``detail``."""
    monkeypatch.setenv("YUNEXPRESS_APP_ID", "env-app-id")
    monkeypatch.setenv("YUNEXPRESS_APP_SECRET", "env-app-secret")
    monkeypatch.setenv("YUNEXPRESS_SOURCE_KEY", "env-source-key")
    # Simulate a rolling deployment whose older Pydantic Settings model does
    # not declare the new fields: direct os.environ reading must still work.
    monkeypatch.setattr(integration, "settings", SimpleNamespace())

    class SandboxProductClient:
        async def products(self):
            return {
                "success": True,
                "t": 1720000000000,
                "detail": [
                    {"product_code": "YT-SANDBOX-1",
                     "product_name": "Sandbox Packet",
                     "internal_rate": "must-not-escape"},
                    {"product_code": "YT-SANDBOX-2",
                     "product_name": "Sandbox Express"},
                ],
            }

    async def get_fake():
        return SandboxProductClient()

    monkeypatch.setattr(integration, "_new_client", get_fake)
    assert integration.credentials_configured() is True
    assert await integration.list_yunexpress_products() == [
        {"code": "YT-SANDBOX-1", "name": "Sandbox Packet"},
        {"code": "YT-SANDBOX-2", "name": "Sandbox Express"},
    ]


async def test_destination_product_catalog_is_country_scoped_and_secret_free(
        monkeypatch):
    from thor_platform.config import settings

    monkeypatch.setattr(settings, "YUNEXPRESS_APP_ID", "app-id")
    monkeypatch.setattr(settings, "YUNEXPRESS_APP_SECRET", "app-secret")
    monkeypatch.setattr(settings, "YUNEXPRESS_SOURCE_KEY", "source-key")
    requested_countries = []

    class CountryProductClient:
        async def products_for_country(self, country):
            requested_countries.append(country)
            return {
                "success": True,
                "detail": [{
                    "product_code": "YT-US-1",
                    "product_name": "US Sandbox Packet",
                    "internal_rate": "must-not-escape",
                    "access_token": "must-not-escape",
                }],
            }

    async def get_fake():
        return CountryProductClient()

    monkeypatch.setattr(integration, "_new_client", get_fake)
    result = await integration.list_yunexpress_products_for_country(" us ")

    assert requested_countries == ["US"]
    assert result == [{"code": "YT-US-1", "name": "US Sandbox Packet"}]
    assert "internal_rate" not in str(result)
    assert "access_token" not in str(result)


@pytest.mark.parametrize("country", [None, "", "USA", "U1", "US?debug=1", True])
async def test_destination_product_catalog_rejects_invalid_country_before_client(
        monkeypatch, country):
    constructed = False

    async def fail_if_constructed():
        nonlocal constructed
        constructed = True
        raise AssertionError("invalid country must not construct a client")

    monkeypatch.setattr(integration, "_new_client", fail_if_constructed)
    with pytest.raises(ValueError, match="country_code must be ISO alpha-2"):
        await integration.list_yunexpress_products_for_country(country)
    assert constructed is False


async def test_destination_product_catalog_fails_closed_without_supported_client(
        monkeypatch):
    from thor_platform.config import settings

    monkeypatch.setattr(settings, "YUNEXPRESS_APP_ID", "app-id")
    monkeypatch.setattr(settings, "YUNEXPRESS_APP_SECRET", "app-secret")
    monkeypatch.setattr(settings, "YUNEXPRESS_SOURCE_KEY", "source-key")

    class OldClient:
        async def products(self):
            raise AssertionError("global catalog fallback is forbidden")

    async def get_old_client():
        return OldClient()

    monkeypatch.setattr(integration, "_new_client", get_old_client)
    with pytest.raises(RuntimeError, match="destination product lookup unavailable"):
        await integration.list_yunexpress_products_for_country("US")


async def test_label_and_tracking_are_safe_and_normalized(monkeypatch):
    class StatusClient:
        async def get_label(self, number):
            return {"label": "JVBE", "url": "https://untrusted.invalid/x"}

        async def track(self, number):
            return {"events": [{"status": "IN TRANSIT", "occurred_at": "now",
                                 "location": "Shenzhen", "description": "Departed"}]}

    from thor_platform.config import settings
    monkeypatch.setattr(settings, "YUNEXPRESS_APP_ID", "app-id")
    monkeypatch.setattr(settings, "YUNEXPRESS_APP_SECRET", "app-secret")
    monkeypatch.setattr(settings, "YUNEXPRESS_SOURCE_KEY", "source-key")

    async def get_client():
        return StatusClient()
    monkeypatch.setattr(integration, "_new_client", get_client)
    result = await integration.yunexpress_shipment_status("YT-REAL-1")
    assert result["label_url"] == "data:application/pdf;base64,JVBE"
    assert result["tracking_status"] == "in_transit"
    assert result["tracking_events"][0]["location"] == "Shenzhen"
    assert "untrusted" not in str(result)


async def test_booking_succeeded_intent_is_finalized_by_normal_saga():
    from MAPstore.services.shop_erp.fulfillment_saga import enqueue_fulfillment_saga

    existing = SimpleNamespace(status="booking_succeeded", items=[],
                               tracking_no="YT-REAL-1", warehouse_id="",
                               carrier="carrier-1")

    class DB:
        async def scalar(self, query):
            return existing

    result = await enqueue_fulfillment_saga(
        DB(), tenant_id="tenant-1", batch_id="batch-1", order_id="order-1",
        operation_key="fulfillment:batch-1:order-1", warehouse_id="warehouse-1",
        carrier="carrier-1", tracking_no="YT-REAL-1",
        items=[{"order_item_id": "line-1", "qty": 1}])
    assert result is existing
    assert existing.status == "pending"
    assert existing.warehouse_id == "warehouse-1"
    assert existing.items == [{"order_item_id": "line-1", "qty": 1}]


async def test_yunexpress_book_failure_does_not_mutate_fulfillment_state(monkeypatch):
    from MAPstore.services.shop_erp import api as erp_api
    from MAPstore.services.shop_erp import yunexpress_api

    row = SimpleNamespace(order_id="order-1", carrier="carrier-1",
                          status="pending", tracking_no="")
    batch = SimpleNamespace(id="batch-1", tenant_id="tenant-1",
                            carrier="carrier-1", status="pending")
    carrier = SimpleNamespace(id="carrier-1", code="YUNTU",
                              api_type="yuntu", config='{"service_code":"YUN-TEST"}')

    class FakeDB:
        def __init__(self):
            self.calls = 0

        async def scalar(self, query):
            self.calls += 1
            # batch, carrier, booking intent, in that order
            return [batch, carrier, None][self.calls - 1]

        async def scalars(self, query):
            class Result:
                def all(self_nonlocal):
                    return [row]
            return Result()

        def add(self, value):
            self.intent = value

        async def commit(self):
            return None

        async def rollback(self):
            return None

    async def fail_booking(**kwargs):
        raise RuntimeError("provider down")

    async def products_for_country(country):
        assert country == "US"
        return [{"code": "YUN-TEST", "name": "Sandbox"}]

    async def should_not_ship(*args, **kwargs):
        raise AssertionError("shipment saga must not be entered")

    monkeypatch.setattr(yunexpress_api, "list_yunexpress_products_for_country",
                        products_for_country)
    monkeypatch.setattr(yunexpress_api, "create_yunexpress_waybill", fail_booking)
    monkeypatch.setattr(yunexpress_api, "recover_yunexpress_waybill",
                        lambda reference: _empty_tracking())
    monkeypatch.setattr(erp_api, "ship_batch", should_not_ship)

    with pytest.raises(Exception) as raised:
        await yunexpress_api.yunexpress_book_batch(
            "batch-1", yunexpress_api.YunExpressBookIn(),
            SimpleNamespace(tenant_id="tenant-1"), FakeDB())
    assert getattr(raised.value, "status_code", None) == 503
    assert row.status == "pending"
    assert row.tracking_no == ""
    assert batch.status == "pending"


async def test_concurrent_cancel_request_is_not_overwritten_after_remote_create(
        monkeypatch):
    from MAPstore.services.shop_erp import api as erp_api
    from MAPstore.services.shop_erp import yunexpress_api

    row = SimpleNamespace(order_id="order-race", carrier="carrier-race",
                          status="pending", tracking_no="")
    batch = SimpleNamespace(id="batch-race", tenant_id="tenant-1",
                            carrier="carrier-race", status="draft")
    carrier = SimpleNamespace(
        id="carrier-race", code="YUNEXPRESS", api_type="yuntu",
        config='{"service_code":"YUN-TEST"}')
    intent = SimpleNamespace(
        id="saga-race", carrier="yunexpress", tracking_no="",
        status="booking", locked_at=None, last_error="")

    class FakeDB:
        def __init__(self):
            # Batch/carrier/pre-existing intent, provider-write lease, then
            # the success publisher's batch/saga reads.  ``create`` below
            # switches the saga to cancellation before the publisher can
            # persist a receipt or mutate the visible batch rows.
            self.values = iter([batch, carrier, intent, intent, batch, intent])

        async def scalar(self, query):
            return next(self.values)

        async def scalars(self, query):
            class Result:
                def all(self_nonlocal):
                    return [row]
            return Result()

        async def commit(self):
            return None

    async def detail(*args, **kwargs):
        return {
            "id": "order-race", "order_no": "SHOP-RACE",
            "currency": "USD", "guest_email": "buyer@example.test",
            "address": {"name": "Buyer", "country": "US", "city": "LA",
                        "line1": "1 Main", "phone": "1"},
            "items": [{"id": "line-race", "product_id": "product-race",
                       "product_name": "Widget", "qty": 1,
                       "unit_price_cents": 1000}],
        }

    async def product(**kwargs):
        return {"id": "product-race", "tenant_id": "tenant-1",
                "weight_g": 100}

    async def variants(**kwargs):
        return []

    async def create(**kwargs):
        intent.status = "cancel_pending"
        return "YT-RACE"

    async def products_for_country(country):
        assert country == "US"
        return [{"code": "YUN-TEST", "name": "Sandbox"}]

    async def should_not_ship(*args, **kwargs):
        raise AssertionError("cancelled booking must never enter shipment saga")

    async def record_receipt(*args, **kwargs):
        # This regression isolates the cancellation race.  Receipt persistence
        # itself is covered by the database-backed booking tests below.
        return SimpleNamespace()

    monkeypatch.setattr(yunexpress_api.erp_order_client, "order_detail", detail)
    monkeypatch.setattr(yunexpress_api.erp_api.catalog_client, "product", product)
    monkeypatch.setattr(yunexpress_api.erp_api.catalog_client, "variants", variants)
    monkeypatch.setattr(yunexpress_api, "list_yunexpress_products_for_country",
                        products_for_country)
    monkeypatch.setattr(yunexpress_api, "recover_yunexpress_waybill",
                        lambda reference: _empty_tracking())
    monkeypatch.setattr(yunexpress_api, "create_yunexpress_waybill", create)
    monkeypatch.setattr(yunexpress_api, "_record_booking_receipt",
                        record_receipt)
    monkeypatch.setattr(erp_api, "ship_batch", should_not_ship)

    with pytest.raises(HTTPException) as exc:
        await yunexpress_api.yunexpress_book_batch(
            batch.id, yunexpress_api.YunExpressBookIn(),
            SimpleNamespace(tenant_id="tenant-1", user_id="operator-1"), FakeDB())
    assert exc.value.status_code == 409
    assert intent.status == "cancel_pending"
    assert intent.tracking_no == "YT-RACE"


async def test_yunexpress_booking_is_cancellable_before_explicit_handover(
        db_session, monkeypatch):
    """A provider waybill is a booked label, not an irreversible shipment."""
    from datetime import datetime

    from MAPstore.services.shop_erp import api as erp_api
    from MAPstore.services.shop_erp import fulfillment_saga, yunexpress_api

    carrier = ErpCarrier(
        id="carrier-booked", tenant_id="seller-1", code="YUN-BOOKED",
        name="YunExpress Sandbox", api_type="yuntu", is_active=True,
        config='{"service_code":"YUN-TEST"}')
    batch = ErpFulfillmentBatch(
        id="batch-booked", tenant_id="seller-1", carrier=carrier.id,
        status="draft", order_count=1)
    item = ErpFulfillmentItem(
        tenant_id="seller-1", batch_id=batch.id, order_id="order-booked",
        order_no="SHOP-BOOKED", carrier=carrier.id, status="pending")
    db_session.add_all([carrier, batch, item])
    await db_session.commit()

    async def detail(*args, **kwargs):
        return {
            "id": "order-booked", "order_no": "SHOP-BOOKED",
            "currency": "USD", "address": {
                "name": "Sandbox Buyer", "phone": "1", "country": "US",
                "state": "CA", "city": "LA", "line1": "1 Main",
                "zip": "90001"},
            "items": [{"id": "line-booked", "product_id": "product-booked",
                       "product_name": "Widget", "qty": 1,
                       "unit_price_cents": 1000}],
        }

    async def product(**kwargs):
        return {"id": "product-booked", "tenant_id": "seller-1",
                "weight_g": 120, "hs_code": "851762",
                "country_of_origin": "CN"}

    async def variants(**kwargs):
        return []

    created = []

    async def create(**kwargs):
        created.append(kwargs)
        return "YT-BOOKED-1"

    async def recover(reference):
        assert reference == "SHOP-BOOKED"
        return ""

    async def products_for_country(country):
        assert country == "US"
        return [{"code": "YUN-TEST", "name": "Sandbox"}]

    cancelled = []

    async def cancel(reference, *, reason=""):
        cancelled.append((reference, reason))

    monkeypatch.setattr(yunexpress_api.erp_order_client, "order_detail", detail)
    monkeypatch.setattr(yunexpress_api.erp_api.catalog_client, "product", product)
    monkeypatch.setattr(yunexpress_api.erp_api.catalog_client, "variants", variants)
    monkeypatch.setattr(yunexpress_api, "list_yunexpress_products_for_country",
                        products_for_country)
    monkeypatch.setattr(yunexpress_api, "create_yunexpress_waybill", create)
    monkeypatch.setattr(yunexpress_api, "recover_yunexpress_waybill", recover)
    monkeypatch.setattr(erp_api, "cancel_yunexpress_waybill", cancel)

    booked = await yunexpress_api.yunexpress_book_batch(
        batch.id, yunexpress_api.YunExpressBookIn(), _auth(), db_session)
    assert booked == {
        "ok": True, "status": "booked", "booked": 1, "queued": 0,
        "provider": "yunexpress", "tracking_numbers": {
            "order-booked": "YT-BOOKED-1"},
    }
    await db_session.refresh(batch)
    await db_session.refresh(item)
    saga = await db_session.scalar(select(ErpFulfillmentSaga).where(
        ErpFulfillmentSaga.batch_id == batch.id))
    assert batch.status == item.status == "booked"
    assert item.tracking_no == "YT-BOOKED-1"
    assert saga and saga.status == "booking_succeeded" and saga.items == []
    receipt = await db_session.scalar(select(ErpYunExpressBookingReceipt).where(
        ErpYunExpressBookingReceipt.saga_id == saga.id))
    assert receipt is not None
    assert receipt.provider == "yunexpress"
    assert receipt.service_code == "YUN-TEST"
    assert receipt.customer_order_no == "SHOP-BOOKED"
    assert receipt.destination_country == "US"
    assert receipt.tracking_no == "YT-BOOKED-1"
    assert receipt.status == "accepted"
    assert receipt.provider_accepted_at is not None
    assert len(receipt.payload_sha256) == 64
    # The receipt stores a digest, never the raw recipient request payload.
    persisted = {column.name: getattr(receipt, column.name)
                 for column in receipt.__table__.columns}
    assert "Sandbox Buyer" not in str(persisted)
    assert "90001" not in str(persisted)

    # Retrying a booked batch performs no second carrier write and recovers
    # exactly the existing immutable evidence row.
    repeated = await yunexpress_api.yunexpress_book_batch(
        batch.id, yunexpress_api.YunExpressBookIn(), _auth(), db_session)
    assert repeated == booked
    receipts = (await db_session.scalars(select(ErpYunExpressBookingReceipt).where(
        ErpYunExpressBookingReceipt.saga_id == saga.id))).all()
    assert [row.id for row in receipts] == [receipt.id]
    assert len(created) == 1

    # The background worker must not transform a printable label into a
    # shipment behind the operator's back.
    assert await fulfillment_saga._claim(
        db_session, limit=10, now=datetime.utcnow()) == []

    cancelled_result = await erp_api.cancel_fulfillment_batch(
        batch.id, _auth(), db_session)
    assert cancelled_result == {"ok": True, "status": "cancelled",
                                "remote_cancelled": 1, "retained_sagas": 1}
    assert cancelled == [("SHOP-BOOKED", "ERP fulfillment batch cancelled")]
    await db_session.refresh(batch)
    await db_session.refresh(item)
    await db_session.refresh(saga)
    assert batch.status == item.status == saga.status == "cancelled"


async def test_yunexpress_provider_failure_leaves_no_booking_receipt(
        db_session, monkeypatch):
    """Provider errors may retain a retry intent, never fabricated evidence."""
    from MAPstore.services.shop_erp import yunexpress_api

    carrier = ErpCarrier(
        id="carrier-receipt-fail", tenant_id="seller-1", code="YUN-FAIL",
        name="YunExpress Sandbox", api_type="yuntu", is_active=True,
        config='{"service_code":"YUN-TEST"}')
    batch = ErpFulfillmentBatch(
        id="batch-receipt-fail", tenant_id="seller-1", carrier=carrier.id,
        status="draft", order_count=1)
    item = ErpFulfillmentItem(
        tenant_id="seller-1", batch_id=batch.id, order_id="order-receipt-fail",
        order_no="SHOP-RECEIPT-FAIL", carrier=carrier.id, status="pending")
    db_session.add_all([carrier, batch, item])
    await db_session.commit()

    async def detail(*args, **kwargs):
        return {
            "id": "order-receipt-fail", "order_no": "SHOP-RECEIPT-FAIL",
            "currency": "USD", "address": {"name": "Buyer", "phone": "1",
                                                "country": "US", "city": "LA",
                                                "line1": "1 Main", "zip": "90001"},
            "items": [{"id": "line-receipt-fail",
                       "product_id": "product-receipt-fail", "qty": 1,
                       "unit_price_cents": 1000}],
        }

    async def product(**kwargs):
        return {"id": "product-receipt-fail", "tenant_id": "seller-1",
                "weight_g": 100, "hs_code": "851762",
                "country_of_origin": "CN"}

    async def variants(**kwargs):
        return []

    async def products_for_country(country):
        assert country == "US"
        return [{"code": "YUN-TEST", "name": "Sandbox"}]

    async def recover(reference):
        assert reference == "SHOP-RECEIPT-FAIL"
        return ""

    async def provider_failure(**kwargs):
        raise RuntimeError("provider private failure")

    monkeypatch.setattr(yunexpress_api.erp_order_client, "order_detail", detail)
    monkeypatch.setattr(yunexpress_api.erp_api.catalog_client, "product", product)
    monkeypatch.setattr(yunexpress_api.erp_api.catalog_client, "variants", variants)
    monkeypatch.setattr(yunexpress_api, "list_yunexpress_products_for_country",
                        products_for_country)
    monkeypatch.setattr(yunexpress_api, "recover_yunexpress_waybill", recover)
    monkeypatch.setattr(yunexpress_api, "create_yunexpress_waybill",
                        provider_failure)

    with pytest.raises(HTTPException) as exc:
        await yunexpress_api.yunexpress_book_batch(
            batch.id, yunexpress_api.YunExpressBookIn(), _auth(), db_session)
    assert exc.value.status_code == 503
    assert "private failure" not in str(exc.value.detail)
    assert await db_session.scalar(select(ErpYunExpressBookingReceipt).where(
        ErpYunExpressBookingReceipt.batch_id == batch.id)) is None
    await db_session.refresh(batch)
    await db_session.refresh(item)
    # A provider failure is now an explicit recovery/cancellation state rather
    # than an invisible draft batch.  No tracking or immutable receipt is
    # fabricated, but the operator can see and resolve the failed booking.
    assert batch.status == "booking_failed" and item.status == "booking_failed"
    saga = await db_session.scalar(select(ErpFulfillmentSaga).where(
        ErpFulfillmentSaga.batch_id == batch.id))
    assert saga is not None
    assert saga.status == "booking_failed"
    assert saga.tracking_no == ""
    assert saga.locked_at is None
    assert "private failure" not in saga.last_error


async def test_booking_recovery_publishes_remote_label_without_second_create(
        db_session, monkeypatch):
    """A retry may publish a remote waybill while another create lease lives.

    This models the important crash window: YunExpress accepted a create, but
    the worker died before it could persist the tracking number locally.  The
    retry must query the stable customer reference and publish that evidence;
    it must not issue a second provider create merely because the prior lease
    has not expired yet.
    """
    from datetime import datetime

    from MAPstore.services.shop_erp import yunexpress_api

    carrier = ErpCarrier(
        id="carrier-recovery", tenant_id="seller-1", code="YUN-RECOVERY",
        name="YunExpress Sandbox", api_type="yuntu", is_active=True,
        config='{"service_code":"YUN-TEST"}')
    batch = ErpFulfillmentBatch(
        id="batch-recovery", tenant_id="seller-1", carrier=carrier.id,
        status="draft", order_count=1)
    item = ErpFulfillmentItem(
        tenant_id="seller-1", batch_id=batch.id, order_id="order-recovery",
        order_no="SHOP-RECOVERY", carrier=carrier.id, status="pending")
    saga = ErpFulfillmentSaga(
        id="saga-recovery", tenant_id="seller-1", batch_id=batch.id,
        order_id=item.order_id,
        operation_key=f"fulfillment:{batch.id}:{item.order_id}",
        carrier="yunexpress", tracking_no="", status="booking",
        locked_at=datetime.utcnow(), items=[])
    db_session.add_all([carrier, batch, item, saga])
    await db_session.commit()

    async def detail(order_id, *args, **kwargs):
        assert order_id == item.order_id
        return {
            "id": item.order_id, "order_no": item.order_no,
            "currency": "USD", "address": {
                "name": "Buyer", "phone": "1", "country": "US",
                "city": "LA", "line1": "1 Main", "zip": "90001"},
            "items": [{"id": "line-recovery", "product_id": "product-recovery",
                       "qty": 1, "unit_price_cents": 1000}],
        }

    async def product(**kwargs):
        return {"id": "product-recovery", "tenant_id": "seller-1",
                "weight_g": 100, "hs_code": "851762",
                "country_of_origin": "CN"}

    async def variants(**kwargs):
        return []

    async def products_for_country(country):
        assert country == "US"
        return [{"code": "YUN-TEST", "name": "Sandbox"}]

    async def recover(reference):
        assert reference == item.order_no
        return "YT-RECOVERED-1"

    async def must_not_create(**kwargs):
        raise AssertionError("recovered YunExpress waybill must not be recreated")

    monkeypatch.setattr(yunexpress_api.erp_order_client, "order_detail", detail)
    monkeypatch.setattr(yunexpress_api.erp_api.catalog_client, "product", product)
    monkeypatch.setattr(yunexpress_api.erp_api.catalog_client, "variants", variants)
    monkeypatch.setattr(yunexpress_api, "list_yunexpress_products_for_country",
                        products_for_country)
    monkeypatch.setattr(yunexpress_api, "recover_yunexpress_waybill", recover)
    monkeypatch.setattr(yunexpress_api, "create_yunexpress_waybill", must_not_create)

    result = await yunexpress_api.yunexpress_book_batch(
        batch.id, yunexpress_api.YunExpressBookIn(), _auth(), db_session)
    assert result["tracking_numbers"] == {item.order_id: "YT-RECOVERED-1"}
    await db_session.refresh(batch)
    await db_session.refresh(item)
    await db_session.refresh(saga)
    assert batch.status == item.status == "booked"
    assert saga.status == "booking_succeeded"
    assert saga.tracking_no == item.tracking_no == "YT-RECOVERED-1"
    receipt = await db_session.scalar(select(ErpYunExpressBookingReceipt).where(
        ErpYunExpressBookingReceipt.saga_id == saga.id))
    assert receipt is not None and receipt.tracking_no == "YT-RECOVERED-1"


async def test_explicit_yunexpress_handover_uses_only_receipt_tracking(
        db_session, monkeypatch):
    """A booked provider label cannot be replaced by the handover request."""
    from MAPstore.services.shop_erp import api as erp_api

    carrier = ErpCarrier(
        id="carrier-receipt-handover", tenant_id="seller-1", code="YUN-HANDOVER",
        name="YunExpress", api_type="yuntu", is_active=True)
    batch = ErpFulfillmentBatch(
        id="batch-receipt-handover", tenant_id="seller-1", carrier=carrier.id,
        status="booked", order_count=1)
    item = ErpFulfillmentItem(
        tenant_id="seller-1", batch_id=batch.id,
        order_id="order-receipt-handover", order_no="SHOP-HANDOVER",
        carrier=carrier.id, status="booked", tracking_no="YT-IMMUTABLE-1",
        order_item_id="line-receipt-handover", qty=1)
    saga = ErpFulfillmentSaga(
        id="saga-receipt-handover", tenant_id="seller-1", batch_id=batch.id,
        order_id=item.order_id,
        operation_key="fulfillment:batch-receipt-handover:order-receipt-handover",
        carrier="yunexpress", tracking_no="YT-IMMUTABLE-1",
        status="booking_succeeded", items=[])
    receipt = ErpYunExpressBookingReceipt(
        id="receipt-handover", tenant_id="seller-1", batch_id=batch.id,
        saga_id=saga.id, order_id=item.order_id, provider="yunexpress",
        service_code="YUN-TEST", customer_order_no="SHOP-HANDOVER",
        destination_country="US", tracking_no="YT-IMMUTABLE-1",
        payload_sha256="b" * 64, status="accepted")
    db_session.add_all([carrier, batch, item, saga, receipt])
    await db_session.commit()

    async def detail(*args, **kwargs):
        return {
            "id": item.order_id, "order_no": "SHOP-HANDOVER",
            "address": {"country": "US"},
            "items": [{"id": item.order_item_id, "product_id": "product-1",
                       "variant_id": "", "qty": 1, "shipped_qty": 0,
                       "cancelled_qty": 0}],
        }

    captured = []

    async def enqueue(*args, **kwargs):
        captured.append(kwargs)
        return object()

    async def warehouse(*args, **kwargs):
        return "warehouse-handover"

    async def no_dispatch(**kwargs):
        return 0

    monkeypatch.setattr(erp_api.erp_order_client, "order_detail", detail)
    monkeypatch.setattr(erp_api, "enqueue_fulfillment_saga", enqueue)
    monkeypatch.setattr(erp_api, "_default_warehouse", warehouse)
    monkeypatch.setattr(erp_api, "route_fulfillment_package", warehouse)
    monkeypatch.setattr(erp_api, "dispatch_pending_fulfillment_sagas", no_dispatch)

    with pytest.raises(HTTPException) as exc:
        await erp_api.ship_batch(
            batch.id, erp_api.ShipIn(tracking={item.order_id: {
                "tracking_no": "ATTEMPTED-OVERRIDE"}}), _auth(), db_session)
    assert exc.value.status_code == 409
    assert captured == []

    # Editing/deleting the carrier master after booking must not turn a
    # provider receipt into a free-form manual tracking shipment.
    carrier.api_type = "manual"
    await db_session.commit()
    with pytest.raises(HTTPException) as exc:
        await erp_api.ship_batch(
            batch.id, erp_api.ShipIn(tracking={item.order_id: {
                "tracking_no": "ATTEMPTED-STALE-MAPPING"}}),
            _auth(), db_session)
    assert exc.value.status_code == 409
    assert "carrier mapping" in str(exc.value.detail)
    assert captured == []
    carrier.api_type = "yuntu"
    await db_session.commit()

    result = await erp_api.ship_batch(
        batch.id, erp_api.ShipIn(), _auth(), db_session)
    assert result["queued"] == 1
    assert captured[0]["tracking_no"] == "YT-IMMUTABLE-1"
    assert captured[0]["carrier"] == "yunexpress"


async def test_explicit_handover_rejects_mixed_booked_yunexpress_items(
        db_session, monkeypatch):
    """A new line must not silently hitchhike on an existing provider label."""
    from MAPstore.services.shop_erp import api as erp_api

    carrier = ErpCarrier(
        id="carrier-receipt-mixed", tenant_id="seller-1", code="YUN-MIXED",
        name="YunExpress", api_type="yuntu", is_active=True)
    batch = ErpFulfillmentBatch(
        id="batch-receipt-mixed", tenant_id="seller-1", carrier=carrier.id,
        status="booked", order_count=1)
    booked = ErpFulfillmentItem(
        tenant_id="seller-1", batch_id=batch.id, order_id="order-receipt-mixed",
        order_no="SHOP-MIXED", carrier=carrier.id, status="booked",
        tracking_no="YT-MIXED-1", order_item_id="line-mixed-1", qty=1)
    pending = ErpFulfillmentItem(
        tenant_id="seller-1", batch_id=batch.id, order_id="order-receipt-mixed",
        order_no="SHOP-MIXED", carrier=carrier.id, status="pending",
        order_item_id="line-mixed-2", qty=1)
    saga = ErpFulfillmentSaga(
        id="saga-receipt-mixed", tenant_id="seller-1", batch_id=batch.id,
        order_id=booked.order_id, operation_key="fulfillment:batch-mixed:order-mixed",
        carrier="yunexpress", tracking_no="YT-MIXED-1",
        status="booking_succeeded", items=[])
    receipt = ErpYunExpressBookingReceipt(
        id="receipt-mixed", tenant_id="seller-1", batch_id=batch.id,
        saga_id=saga.id, order_id=booked.order_id, provider="yunexpress",
        service_code="YUN-TEST", customer_order_no="SHOP-MIXED",
        destination_country="US", tracking_no="YT-MIXED-1",
        payload_sha256="c" * 64, status="accepted")
    db_session.add_all([carrier, batch, booked, pending, saga, receipt])
    await db_session.commit()

    async def detail(*args, **kwargs):
        return {"id": booked.order_id, "order_no": "SHOP-MIXED", "items": []}

    monkeypatch.setattr(erp_api.erp_order_client, "order_detail", detail)
    with pytest.raises(HTTPException) as exc:
        await erp_api.ship_batch(batch.id, erp_api.ShipIn(), _auth(), db_session)
    assert exc.value.status_code == 409
    assert "mixed booked" in str(exc.value.detail)


async def test_yunexpress_booking_rejects_unavailable_destination_service_without_mutation(
        db_session, monkeypatch):
    """A provider catalog miss must occur before saga or waybill creation."""
    from MAPstore.services.shop_erp import yunexpress_api

    carrier = ErpCarrier(
        id="carrier-country-reject", tenant_id="seller-1",
        code="YUN-COUNTRY-REJECT", name="YunExpress Sandbox",
        api_type="yuntu", is_active=True,
        config='{"service_code":"YT-NOT-AVAILABLE"}')
    batch = ErpFulfillmentBatch(
        id="batch-country-reject", tenant_id="seller-1", carrier=carrier.id,
        status="draft", order_count=1)
    item = ErpFulfillmentItem(
        tenant_id="seller-1", batch_id=batch.id,
        order_id="order-country-reject", order_no="SHOP-COUNTRY-REJECT",
        carrier=carrier.id, status="pending")
    db_session.add_all([carrier, batch, item])
    await db_session.commit()

    async def detail(*args, **kwargs):
        return {
            "id": "order-country-reject", "order_no": "SHOP-COUNTRY-REJECT",
            "currency": "USD", "address": {
                "name": "Sandbox Buyer", "phone": "1", "country": "US",
                "state": "CA", "city": "LA", "line1": "1 Main",
                "zip": "90001"},
            "items": [{"id": "line-country-reject",
                       "product_id": "product-country-reject",
                       "product_name": "Widget", "qty": 1,
                       "unit_price_cents": 1000}],
        }

    countries = []
    create_calls = []

    async def products_for_country(country):
        countries.append(country)
        return [{"code": "YT-AVAILABLE-ELSEWHERE", "name": "Other service"}]

    async def must_not_create(**kwargs):
        create_calls.append(kwargs)
        raise AssertionError("unavailable service must not create a waybill")

    monkeypatch.setattr(yunexpress_api.erp_order_client, "order_detail", detail)
    monkeypatch.setattr(yunexpress_api, "list_yunexpress_products_for_country",
                        products_for_country)
    monkeypatch.setattr(yunexpress_api, "create_yunexpress_waybill",
                        must_not_create)

    with pytest.raises(HTTPException) as exc:
        await yunexpress_api.yunexpress_book_batch(
            batch.id, yunexpress_api.YunExpressBookIn(), _auth(), db_session)
    assert exc.value.status_code == 409
    assert countries == ["US"]
    assert create_calls == []
    await db_session.refresh(batch)
    await db_session.refresh(item)
    assert batch.status == "draft"
    assert item.status == "pending" and item.tracking_no == ""
    assert await db_session.scalar(select(ErpFulfillmentSaga).where(
        ErpFulfillmentSaga.batch_id == batch.id)) is None


async def test_yunexpress_booking_maps_destination_catalog_outage_to_503_before_mutation(
        db_session, monkeypatch):
    from MAPstore.services.shop_erp import yunexpress_api

    carrier = ErpCarrier(
        id="carrier-country-outage", tenant_id="seller-1",
        code="YUN-COUNTRY-OUTAGE", name="YunExpress Sandbox",
        api_type="yuntu", is_active=True,
        config='{"service_code":"YUN-TEST"}')
    batch = ErpFulfillmentBatch(
        id="batch-country-outage", tenant_id="seller-1", carrier=carrier.id,
        status="draft", order_count=1)
    item = ErpFulfillmentItem(
        tenant_id="seller-1", batch_id=batch.id,
        order_id="order-country-outage", order_no="SHOP-COUNTRY-OUTAGE",
        carrier=carrier.id, status="pending")
    db_session.add_all([carrier, batch, item])
    await db_session.commit()

    async def detail(*args, **kwargs):
        return {
            "id": "order-country-outage", "order_no": "SHOP-COUNTRY-OUTAGE",
            "currency": "USD", "address": {
                "name": "Sandbox Buyer", "phone": "1", "country": "US",
                "state": "CA", "city": "LA", "line1": "1 Main",
                "zip": "90001"},
            "items": [{"id": "line-country-outage",
                       "product_id": "product-country-outage",
                       "product_name": "Widget", "qty": 1,
                       "unit_price_cents": 1000}],
        }

    async def unavailable_catalog(country):
        assert country == "US"
        raise RuntimeError("provider timeout with private detail")

    async def must_not_create(**kwargs):
        raise AssertionError("catalog outage must not create a waybill")

    monkeypatch.setattr(yunexpress_api.erp_order_client, "order_detail", detail)
    monkeypatch.setattr(yunexpress_api, "list_yunexpress_products_for_country",
                        unavailable_catalog)
    monkeypatch.setattr(yunexpress_api, "create_yunexpress_waybill",
                        must_not_create)

    with pytest.raises(HTTPException) as exc:
        await yunexpress_api.yunexpress_book_batch(
            batch.id, yunexpress_api.YunExpressBookIn(), _auth(), db_session)
    assert exc.value.status_code == 503
    assert "private detail" not in str(exc.value.detail)
    await db_session.refresh(batch)
    await db_session.refresh(item)
    assert batch.status == "draft"
    assert item.status == "pending" and item.tracking_no == ""
    assert await db_session.scalar(select(ErpFulfillmentSaga).where(
        ErpFulfillmentSaga.batch_id == batch.id)) is None


async def test_destination_product_lookup_is_deduplicated_within_one_booking_request(
        monkeypatch):
    from MAPstore.services.shop_erp import yunexpress_api

    calls = []

    async def products_for_country(country):
        calls.append(country)
        return [{"code": "YUN-TEST", "name": "Sandbox"}]

    monkeypatch.setattr(yunexpress_api, "list_yunexpress_products_for_country",
                        products_for_country)
    cache = {}
    detail = {"address": {"country": " us "}}
    assert await yunexpress_api._require_destination_service(
        detail, "YUN-TEST", products_by_country=cache) == "US"
    assert await yunexpress_api._require_destination_service(
        detail, "YUN-TEST", products_by_country=cache) == "US"
    assert calls == ["US"]


async def test_destination_product_lookup_accepts_order_country_code_alias(
        monkeypatch):
    """Order snapshots may use either documented ISO country field name."""
    from MAPstore.services.shop_erp import yunexpress_api

    calls = []

    async def products_for_country(country):
        calls.append(country)
        return [{"code": "YUN-TEST", "name": "Sandbox"}]

    monkeypatch.setattr(yunexpress_api, "list_yunexpress_products_for_country",
                        products_for_country)
    assert await yunexpress_api._require_destination_service(
        {"address": {"country_code": "us"}}, "YUN-TEST",
        products_by_country={}) == "US"
    assert calls == ["US"]


@pytest.mark.parametrize("country", [None, "", "USA", "U1", True])
async def test_destination_service_rejects_missing_or_invalid_country_before_lookup(
        monkeypatch, country):
    from MAPstore.services.shop_erp import yunexpress_api

    looked_up = False

    async def must_not_lookup(destination):
        nonlocal looked_up
        looked_up = True
        raise AssertionError("invalid destination must not query YunExpress")

    monkeypatch.setattr(yunexpress_api, "list_yunexpress_products_for_country",
                        must_not_lookup)
    with pytest.raises(HTTPException) as exc:
        await yunexpress_api._require_destination_service(
            {"address": {"country": country}}, "YUN-TEST",
            products_by_country={})
    assert exc.value.status_code == 409
    assert looked_up is False


async def test_booking_request_digest_covers_reference_and_normalized_payload():
    """The evidence hash represents the client call, not a stored payload."""
    from MAPstore.services.shop_erp import yunexpress_api

    payload = {
        "id": "order-1",
        "address": {"name": "Buyer", "country": "US", "line1": "1 Main"},
    }
    items = [{"id": "line-1", "qty": 1, "unit_weight_g": 100}]
    first = yunexpress_api._booking_payload_sha256(
        order=payload, items=items, service_code="YUN-TEST",
        customer_order_number="SHOP-1")
    same = yunexpress_api._booking_payload_sha256(
        order=dict(payload), items=list(items), service_code="YUN-TEST",
        customer_order_number="SHOP-1")
    changed_reference = yunexpress_api._booking_payload_sha256(
        order=payload, items=items, service_code="YUN-TEST",
        customer_order_number="SHOP-2")
    assert first == same
    assert len(first) == 64
    assert first != changed_reference
    assert "Buyer" not in first and "1 Main" not in first


async def test_booking_receipt_is_idempotent_and_rejects_mutated_evidence(
        db_session):
    from datetime import datetime

    from MAPstore.services.shop_erp import yunexpress_api

    kwargs = {
        "tenant_id": "seller-receipt",
        "batch_id": "batch-receipt",
        "saga_id": "saga-receipt",
        "order_id": "order-receipt",
        "service_code": "YUN-TEST",
        "customer_order_no": "SHOP-RECEIPT",
        "destination_country": "US",
        "tracking_no": "YT-RECEIPT-1",
        "payload_sha256": "a" * 64,
        "provider_accepted_at": datetime.utcnow(),
    }
    first = await yunexpress_api._record_booking_receipt(db_session, **kwargs)
    await db_session.commit()
    second = await yunexpress_api._record_booking_receipt(db_session, **kwargs)
    assert second.id == first.id

    with pytest.raises(HTTPException) as exc:
        await yunexpress_api._record_booking_receipt(
            db_session, **{**kwargs, "tracking_no": "YT-DIFFERENT"})
    assert exc.value.status_code == 409
    await db_session.refresh(first)
    assert first.tracking_no == "YT-RECEIPT-1"
    assert first.service_code == "YUN-TEST"
    assert first.order_id == "order-receipt"


async def _empty_tracking():
    return ""


async def test_authoritative_declarations_join_order_money_to_catalog_weight(
        monkeypatch):
    from MAPstore.services.shop_erp import yunexpress_api

    async def product(*, tenant_id, product_id, db=None):
        assert tenant_id == "seller-1"
        return {"id": product_id, "tenant_id": tenant_id,
                "weight_g": 350, "hs_code": "851762",
                "country_of_origin": "CN"}

    async def variants(**kwargs):
        return [{"id": "variant-1", "product_id": "product-1",
                 "weight_g": 420}]

    monkeypatch.setattr(yunexpress_api.erp_api.catalog_client,
                        "product", product)
    monkeypatch.setattr(yunexpress_api.erp_api.catalog_client,
                        "variants", variants)
    result = await yunexpress_api._authoritative_declarations({
        "currency": "USD",
        "items": [{
            "id": "line-1", "product_id": "product-1",
            "variant_id": "variant-1", "variant_sku": "SKU-1",
            "product_name": "Widget", "qty": 2,
            "unit_price_cents": 1299,
        }],
    }, "seller-1")
    assert result == [{
        "id": "line-1", "product_id": "product-1",
        "variant_id": "variant-1", "variant_sku": "SKU-1",
        "product_name": "Widget", "qty": 2,
        "unit_price_cents": 1299, "sku_code": "SKU-1",
        "unit_weight_g": 420, "hs_code": "851762",
        "country_of_origin": "CN",
    }]


async def test_authoritative_declarations_fail_closed_without_weight(
        monkeypatch):
    from MAPstore.services.shop_erp import yunexpress_api

    async def product(**kwargs):
        return {"id": "product-1", "tenant_id": "seller-1",
                "weight_g": 0}

    async def variants(**kwargs):
        return []

    monkeypatch.setattr(yunexpress_api.erp_api.catalog_client,
                        "product", product)
    monkeypatch.setattr(yunexpress_api.erp_api.catalog_client,
                        "variants", variants)
    with pytest.raises(ValueError, match="unit_weight_g"):
        await yunexpress_api._authoritative_declarations({
            "items": [{"product_id": "product-1", "qty": 1,
                       "unit_price_cents": 1000}],
        }, "seller-1")


def _auth():
    return AuthContext(user_id="operator-1", tenant_id="seller-1",
                       role="owner")


async def _cancellable_batch(db_session, suffix: str):
    carrier = ErpCarrier(
        id=f"carrier-{suffix}", tenant_id="seller-1",
        code="YUNEXPRESS", name="YunExpress", api_type="yuntu",
        is_active=True)
    batch = ErpFulfillmentBatch(
        id=f"batch-{suffix}", tenant_id="seller-1",
        carrier=carrier.id, status="draft", order_count=1)
    item = ErpFulfillmentItem(
        tenant_id="seller-1", batch_id=batch.id,
        order_id=f"order-{suffix}", order_no=f"SHOP-{suffix}",
        carrier=carrier.id, status="pending")
    saga = ErpFulfillmentSaga(
        id=f"saga-{suffix}", tenant_id="seller-1", batch_id=batch.id,
        order_id=f"order-{suffix}",
        operation_key=f"fulfillment:{suffix}", carrier="yunexpress",
        tracking_no=f"YT-{suffix}", status="booking_succeeded", items=[])
    db_session.add_all([carrier, batch, item, saga])
    await db_session.commit()
    return batch, item, saga


async def test_batch_cancel_confirms_remote_then_retains_cancelled_saga(
        db_session, monkeypatch):
    from MAPstore.services.shop_erp import api as erp_api

    batch, item, saga = await _cancellable_batch(db_session, "cancel-ok")
    calls = []

    async def detail(*args, **kwargs):
        return {"order_no": "SHOP-cancel-ok"}

    async def cancel(reference, *, reason=""):
        calls.append((reference, reason))

    monkeypatch.setattr(erp_api.erp_order_client, "order_detail", detail)
    monkeypatch.setattr(erp_api, "cancel_yunexpress_waybill", cancel)
    result = await erp_api.cancel_fulfillment_batch(
        batch.id, _auth(), db_session)
    assert result == {"ok": True, "status": "cancelled",
                      "remote_cancelled": 1, "retained_sagas": 1}
    assert calls == [("SHOP-cancel-ok", "ERP fulfillment batch cancelled")]
    await db_session.refresh(batch)
    await db_session.refresh(item)
    await db_session.refresh(saga)
    assert batch.status == item.status == saga.status == "cancelled"
    assert await db_session.scalar(select(ErpFulfillmentSaga).where(
        ErpFulfillmentSaga.id == saga.id)) is saga


async def test_batch_cancel_failure_preserves_retryable_remote_state(
        db_session, monkeypatch):
    from MAPstore.services.shop_erp import api as erp_api

    batch, item, saga = await _cancellable_batch(db_session, "cancel-fail")

    async def detail(*args, **kwargs):
        return {"order_no": "SHOP-cancel-fail"}

    async def cancel(*args, **kwargs):
        raise RuntimeError("provider timeout with private detail")

    monkeypatch.setattr(erp_api.erp_order_client, "order_detail", detail)
    monkeypatch.setattr(erp_api, "cancel_yunexpress_waybill", cancel)
    with pytest.raises(HTTPException) as exc:
        await erp_api.cancel_fulfillment_batch(
            batch.id, _auth(), db_session)
    assert exc.value.status_code == 503
    await db_session.refresh(batch)
    await db_session.refresh(item)
    await db_session.refresh(saga)
    assert batch.status == saga.status == "cancel_failed"
    assert item.status == "pending"
    assert "private detail" not in saga.last_error
    assert await db_session.scalar(select(ErpFulfillmentSaga).where(
        ErpFulfillmentSaga.id == saga.id)) is saga


async def test_batch_cancel_refuses_after_any_local_handover(
        db_session, monkeypatch):
    """Never void a provider waybill after a shopper-facing shipment exists."""
    from MAPstore.services.shop_erp import api as erp_api

    batch, item, saga = await _cancellable_batch(db_session, "partial-handover")
    batch.status = "partial"
    item.status = "shipped"
    await db_session.commit()

    async def must_not_cancel(*args, **kwargs):
        raise AssertionError("remote cancellation must not run after handover")

    monkeypatch.setattr(erp_api, "cancel_yunexpress_waybill", must_not_cancel)
    with pytest.raises(HTTPException) as exc:
        await erp_api.cancel_fulfillment_batch(batch.id, _auth(), db_session)
    assert exc.value.status_code == 409
    await db_session.refresh(batch)
    await db_session.refresh(item)
    await db_session.refresh(saga)
    assert batch.status == "partial" and item.status == "shipped"
    assert saga.status == "booking_succeeded"


async def test_multi_order_yunexpress_failure_publishes_partial_state_and_retry_is_idempotent(
        db_session, monkeypatch):
    """The first real label remains visible when a later provider call fails."""
    from MAPstore.services.shop_erp import api as erp_api
    from MAPstore.services.shop_erp import yunexpress_api

    carrier = ErpCarrier(
        id="carrier-batch-partial", tenant_id="seller-1", code="YUN-PARTIAL",
        name="YunExpress Sandbox", api_type="yuntu", is_active=True,
        config='{"service_code":"YUN-TEST"}')
    batch = ErpFulfillmentBatch(
        id="batch-partial", tenant_id="seller-1", carrier=carrier.id,
        status="draft", order_count=2)
    first = ErpFulfillmentItem(
        tenant_id="seller-1", batch_id=batch.id, order_id="order-partial-a",
        order_no="SHOP-PARTIAL-A", carrier=carrier.id, status="pending")
    second = ErpFulfillmentItem(
        tenant_id="seller-1", batch_id=batch.id, order_id="order-partial-b",
        order_no="SHOP-PARTIAL-B", carrier=carrier.id, status="pending")
    db_session.add_all([carrier, batch, first, second])
    await db_session.commit()

    order_numbers = {
        first.order_id: first.order_no,
        second.order_id: second.order_no,
    }

    async def detail(order_id, *args, **kwargs):
        suffix = order_numbers[order_id].rsplit("-", 1)[-1]
        return {
            "id": order_id, "order_no": order_numbers[order_id],
            "currency": "USD", "address": {
                "name": f"Buyer {suffix}", "phone": "1", "country": "US",
                "city": "LA", "line1": "1 Main", "zip": "90001"},
            "items": [{"id": f"line-{suffix}", "product_id": "product-partial",
                       "qty": 1, "unit_price_cents": 1000}],
        }

    async def product(**kwargs):
        return {"id": "product-partial", "tenant_id": "seller-1",
                "weight_g": 100, "hs_code": "851762",
                "country_of_origin": "CN"}

    async def variants(**kwargs):
        return []

    async def products_for_country(country):
        assert country == "US"
        return [{"code": "YUN-TEST", "name": "Sandbox"}]

    async def recover(reference):
        assert reference in set(order_numbers.values())
        return ""

    attempts: list[str] = []

    async def create(*, customer_order_number, **kwargs):
        attempts.append(customer_order_number)
        if customer_order_number == second.order_no and attempts.count(
                customer_order_number) == 1:
            raise RuntimeError("simulated second order provider outage")
        return ("YT-PARTIAL-A" if customer_order_number == first.order_no
                else "YT-PARTIAL-B")

    monkeypatch.setattr(yunexpress_api.erp_order_client, "order_detail", detail)
    monkeypatch.setattr(yunexpress_api.erp_api.catalog_client, "product", product)
    monkeypatch.setattr(yunexpress_api.erp_api.catalog_client, "variants", variants)
    monkeypatch.setattr(yunexpress_api, "list_yunexpress_products_for_country",
                        products_for_country)
    monkeypatch.setattr(yunexpress_api, "recover_yunexpress_waybill", recover)
    monkeypatch.setattr(yunexpress_api, "create_yunexpress_waybill", create)

    with pytest.raises(HTTPException) as exc:
        await yunexpress_api.yunexpress_book_batch(
            batch.id, yunexpress_api.YunExpressBookIn(), _auth(), db_session)
    assert exc.value.status_code == 503
    assert "partially failed" in str(exc.value.detail)

    await db_session.refresh(batch)
    await db_session.refresh(first)
    await db_session.refresh(second)
    assert batch.status == "booking_partial"
    assert (first.status, first.tracking_no) == ("booked", "YT-PARTIAL-A")
    assert (second.status, second.tracking_no) == ("booking_failed", "")
    sagas = (await db_session.scalars(select(ErpFulfillmentSaga).where(
        ErpFulfillmentSaga.batch_id == batch.id))).all()
    saga_by_order = {saga.order_id: saga for saga in sagas}
    assert saga_by_order[first.order_id].status == "booking_succeeded"
    assert saga_by_order[second.order_id].status == "booking_failed"
    assert saga_by_order[second.order_id].locked_at is None
    receipts = (await db_session.scalars(select(ErpYunExpressBookingReceipt).where(
        ErpYunExpressBookingReceipt.batch_id == batch.id))).all()
    assert [(receipt.order_id, receipt.tracking_no) for receipt in receipts] == [
        (first.order_id, "YT-PARTIAL-A")]

    listed = await erp_api.list_fulfillment_batches(_auth(), db_session)
    visible = next(row for row in listed["batches"] if row["id"] == batch.id)
    assert visible["status"] == "booking_partial"
    assert visible["booking_status"] == "partial"
    assert (visible["booked_count"], visible["booking_failed_count"],
            visible["booking_pending_count"]) == (1, 1, 0)

    # Partial booking is not a partial shipment: force recovery/cancellation
    # before any stock movement or Order-facing handover can begin.
    with pytest.raises(HTTPException) as ship_exc:
        await erp_api.ship_batch(batch.id, erp_api.ShipIn(), _auth(), db_session)
    assert ship_exc.value.status_code == 409
    assert "recovery or cancellation" in str(ship_exc.value.detail)

    recovered = await yunexpress_api.yunexpress_book_batch(
        batch.id, yunexpress_api.YunExpressBookIn(), _auth(), db_session)
    assert recovered == {
        "ok": True, "status": "booked", "booked": 2, "queued": 0,
        "provider": "yunexpress", "tracking_numbers": {
            first.order_id: "YT-PARTIAL-A", second.order_id: "YT-PARTIAL-B"},
    }
    # The first order was never sent to create again; only the failed order
    # was retried after its read-only recovery lookup returned no waybill.
    assert attempts.count(first.order_no) == 1
    assert attempts.count(second.order_no) == 2
    await db_session.refresh(batch)
    await db_session.refresh(first)
    await db_session.refresh(second)
    assert batch.status == first.status == second.status == "booked"
    receipts = (await db_session.scalars(select(ErpYunExpressBookingReceipt).where(
        ErpYunExpressBookingReceipt.batch_id == batch.id))).all()
    assert {receipt.order_id for receipt in receipts} == set(order_numbers)


async def test_partial_yunexpress_booking_cancellation_voids_success_and_uncertain_failure(
        db_session, monkeypatch):
    """Cancellation treats booking_failed as remote-risk, not as a free retry."""
    from MAPstore.services.shop_erp import api as erp_api

    carrier = ErpCarrier(
        id="carrier-partial-cancel", tenant_id="seller-1", code="YUN-PARTIAL-CANCEL",
        name="YunExpress Sandbox", api_type="yuntu", is_active=True)
    batch = ErpFulfillmentBatch(
        id="batch-partial-cancel", tenant_id="seller-1", carrier=carrier.id,
        status="booking_partial", order_count=2)
    booked = ErpFulfillmentItem(
        tenant_id="seller-1", batch_id=batch.id, order_id="order-cancel-booked",
        order_no="SHOP-CANCEL-BOOKED", carrier=carrier.id, status="booked",
        tracking_no="YT-CANCEL-BOOKED")
    failed = ErpFulfillmentItem(
        tenant_id="seller-1", batch_id=batch.id, order_id="order-cancel-failed",
        order_no="SHOP-CANCEL-FAILED", carrier=carrier.id,
        status="booking_failed")
    booked_saga = ErpFulfillmentSaga(
        id="saga-cancel-booked", tenant_id="seller-1", batch_id=batch.id,
        order_id=booked.order_id, operation_key="fulfillment:batch-partial-cancel:booked",
        carrier="yunexpress", tracking_no=booked.tracking_no,
        status="booking_succeeded", items=[])
    failed_saga = ErpFulfillmentSaga(
        id="saga-cancel-failed", tenant_id="seller-1", batch_id=batch.id,
        order_id=failed.order_id, operation_key="fulfillment:batch-partial-cancel:failed",
        carrier="yunexpress", tracking_no="", status="booking_failed", items=[])
    receipt = ErpYunExpressBookingReceipt(
        id="receipt-cancel-booked", tenant_id="seller-1", batch_id=batch.id,
        saga_id=booked_saga.id, order_id=booked.order_id, provider="yunexpress",
        service_code="YUN-TEST", customer_order_no=booked.order_no,
        destination_country="US", tracking_no=booked.tracking_no,
        payload_sha256="d" * 64, status="accepted")
    db_session.add_all([
        carrier, batch, booked, failed, booked_saga, failed_saga, receipt])
    await db_session.commit()

    order_numbers = {
        booked.order_id: booked.order_no,
        failed.order_id: failed.order_no,
    }

    async def detail(order_id, *args, **kwargs):
        return {"order_no": order_numbers[order_id]}

    cancelled: list[str] = []

    async def cancel(reference, *, reason=""):
        assert reason == "ERP fulfillment batch cancelled"
        cancelled.append(reference)

    monkeypatch.setattr(erp_api.erp_order_client, "order_detail", detail)
    monkeypatch.setattr(erp_api, "cancel_yunexpress_waybill", cancel)

    result = await erp_api.cancel_fulfillment_batch(
        batch.id, _auth(), db_session)
    assert result == {"ok": True, "status": "cancelled",
                      "remote_cancelled": 2, "retained_sagas": 2}
    assert set(cancelled) == set(order_numbers.values())
    await db_session.refresh(batch)
    await db_session.refresh(booked)
    await db_session.refresh(failed)
    await db_session.refresh(booked_saga)
    await db_session.refresh(failed_saga)
    assert batch.status == booked.status == failed.status == "cancelled"
    assert booked_saga.status == failed_saga.status == "cancelled"
