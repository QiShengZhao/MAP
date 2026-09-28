"""Acceptance gates for the ERP nine-document workbench.

These tests intentionally cover invariants that must not drift between the
service, HTTP API and UI: one canonical nine-type registry, owner-backed
sources, immutable/idempotent snapshots, and no locally fabricated external
issuance.
"""
from types import SimpleNamespace

import pytest
from fastapi import HTTPException

from MAPstore.services.shop_erp import trade_documents as service


EXPECTED_TYPES = {
    "commercial_invoice",
    "packing_list",
    "proforma_invoice",
    "purchase_contract",
    "sales_contract",
    "customs_declaration",
    "certificate_of_origin",
    "shipping_instruction",
    "shipping_document",
}
EXTERNAL_TYPES = {
    "customs_declaration",
    "certificate_of_origin",
    "shipping_document",
}


def test_exactly_nine_canonical_document_types():
    assert set(service.DOCUMENT_TYPES) == EXPECTED_TYPES
    assert len(service.DOCUMENT_TYPES) == 9


def test_external_authority_types_are_explicit_and_not_locally_issued():
    assert service.EXTERNAL_ISSUE_TYPES == EXTERNAL_TYPES


@pytest.mark.asyncio
@pytest.mark.parametrize("document_type", sorted(EXTERNAL_TYPES))
async def test_create_marks_external_documents_pending_not_issued(monkeypatch, document_type):
    snapshot = {
        "source_type": "order", "source_id": "order-a",
        "source_updated_at": "2026-09-04T00:00:00Z",
        "merchant": {"trade_name": "Acme Export"},
        "order": {"order_no": "ORDER-A", "currency": "USD",
                  "total_cents": 1000,
                  "items": [{"product_name": "Tea", "qty": 1,
                             "unit_price_cents": 1000, "unit_weight_g": 100,
                             "country_of_origin": "CN", "hs_code": "0902.10"}],
                  "address": {"name": "Ada Buyer", "country": "US",
                              "city": "New York", "line1": "1 Main Street"}},
        "shipments": [{"carrier": "yunexpress", "tracking_no": "YT123"}],
    }

    async def fake_snapshot(*args, **kwargs):
        return snapshot

    monkeypatch.setattr(service, "source_snapshot", fake_snapshot)

    class DB:
        def __init__(self):
            self.calls = 0
            self.row = None

        async def scalar(self, query):
            self.calls += 1
            return None if self.calls == 1 else 0

        def add(self, row):
            self.row = row

        async def commit(self):
            return None

        async def refresh(self, row):
            row.id = "doc-a"

    db = DB()
    row = await service.create(
        db, "tenant-a", "user-a", document_type=document_type,
        source_type="shop_order", source_id="order-a",
        idempotency_key=f"external-{document_type}",
    )
    assert row.status == "pending_external"
    assert row.status != "issued"


@pytest.mark.asyncio
async def test_source_type_mismatch_fails_closed_before_owner_lookup(monkeypatch):
    async def must_not_read(*args, **kwargs):
        raise AssertionError("owner service must not be read for invalid source mapping")

    monkeypatch.setattr(service.erp_order_client, "order_detail", must_not_read)
    with pytest.raises(HTTPException) as exc:
        await service.source_snapshot(
            object(), "tenant-a", "commercial_invoice", "purchase_order", "order-a")
    assert exc.value.status_code == 422


def test_rendered_snapshot_escapes_untrusted_business_text():
    payload = {
        "title": "Commercial Invoice",
        "document_number_basis": "ORDER-1",
        "total": "USD 10.00",
        "lines": [{
            "product_name": "<script>alert(1)</script>",
            "variant_sku": 'SKU</td><img src=x onerror=alert(1)>',
            "qty": 1,
            "unit_price_cents": 1000,
        }],
    }
    rendered = service.render_html(payload)
    assert "<script>" not in rendered
    assert "<img " not in rendered
    assert "&lt;script&gt;" in rendered


@pytest.mark.asyncio
async def test_idempotency_key_cannot_be_reused_for_changed_input():
    existing = SimpleNamespace(
        document_type="commercial_invoice",
        source_type="shop_order",
        source_id="order-a",
    )

    class DB:
        async def scalar(self, query):
            return existing

    with pytest.raises(HTTPException) as exc:
        await service.create(
            DB(), "tenant-a", "user-a",
            document_type="packing_list", source_type="shop_order",
            source_id="order-a", idempotency_key="same-key-123",
        )
    assert exc.value.status_code == 409


@pytest.mark.asyncio
async def test_idempotent_replay_cannot_bypass_new_completeness_gate():
    existing = SimpleNamespace(
        document_type="commercial_invoice", source_type="order",
        source_id="order-a", snapshot_json={},
    )

    class DB:
        async def scalar(self, query):
            return existing

    with pytest.raises(HTTPException) as exc:
        await service.create(
            DB(), "tenant-a", "user-a", document_type="commercial_invoice",
            source_type="shop_order", source_id="order-a",
            idempotency_key="legacy-incomplete")
    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "trade_document_incomplete"


def test_model_has_tenant_idempotency_and_source_version_constraints():
    from MAPstore.backend.domain.erp_models import ErpTradeDocument

    constraints = {
        constraint.name
        for constraint in ErpTradeDocument.__table__.constraints
        if constraint.name
    }
    assert "uq_erp_trade_documents_tenant_idempotency" in constraints
    assert "uq_erp_trade_documents_source_version" in constraints


def test_api_exposes_complete_list_preview_create_detail_download_contract():
    from MAPstore.services.shop_erp.trade_documents_api import router

    routes = {(route.path, method) for route in router.routes for method in route.methods}
    base = "/v1/erp/trade-documents"
    assert (base, "GET") in routes
    assert (f"{base}/preview", "POST") in routes
    assert (base, "POST") in routes
    assert (f"{base}/{{document_id}}", "GET") in routes
    assert (f"{base}/{{document_id}}/download", "GET") in routes


def test_public_payload_matches_workbench_contract():
    from MAPstore.backend.domain.erp_models import ErpTradeDocument

    row = ErpTradeDocument(
        id="doc-a", document_type="commercial_invoice",
        document_no="CI-ORDER-A-V1", source_type="order",
        source_id="order-a", version=1, status="draft",
        snapshot_digest="a" * 64, source_updated_at="2026-09-04",
        snapshot_json={"currency": "USD", "order": {"total_cents": 1234},
                       "lines": []}, rendered_html="<!doctype html>",
    )
    payload = service.serialize(row, detail=True)
    assert payload["source_type"] == "shop_order"
    assert payload["currency"] == "USD"
    assert payload["total_cents"] == 1234
    assert payload["data"]["order"]["total_cents"] == 1234
    assert payload["html"] == "<!doctype html>"
    assert payload["status"] == "incomplete"
    assert payload["missing_fields"]
    assert "document" not in payload
    assert "idempotency_key" not in payload


def test_pdf_contains_snapshot_identity_not_provider_claims():
    from MAPstore.services.shop_erp.trade_documents_api import _pdf

    row = SimpleNamespace(
        document_type="commercial_invoice",
        document_no="CI-ORDER-1-V1",
        status="draft",
        version=1,
        source_type="shop_order",
        source_id="order-a",
        snapshot_digest="a" * 64,
    )
    body = _pdf(row)
    assert body.startswith(b"%PDF-1.4")
    assert b"CI-ORDER-1-V1" in body
    assert b"Status: draft" in body
    assert b"issued" not in body.lower()


@pytest.mark.asyncio
async def test_download_rejects_legacy_incomplete_snapshot():
    from MAPstore.services.shop_erp.trade_documents_api import download_document

    row = SimpleNamespace(
        id="doc-a", tenant_id="tenant-a",
        document_type="commercial_invoice", document_no="CI-1",
        status="draft", version=1, source_type="order", source_id="order-a",
        snapshot_digest="a" * 64, snapshot_json={}, rendered_html="",
    )

    class DB:
        async def scalar(self, query):
            return row

    with pytest.raises(HTTPException) as exc:
        await download_document(
            "doc-a", format="pdf", db=DB(),
            auth=SimpleNamespace(tenant_id="tenant-a"))
    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "trade_document_incomplete"
