import pytest
from fastapi import HTTPException
from types import SimpleNamespace

from MAPstore.services.shop_erp import trade_documents as td
from MAPstore.services.shop_erp.trade_documents_api import (
    CreateDocumentIn, DocumentIn, _pdf,
)
from MAPstore.backend.domain.erp_models import ErpTradeDocument


ORDER = {"id": "order-1", "order_no": "SHOP-1", "updated_at": "2026-09-04",
         "currency": "USD", "total_cents": 1299,
         "address": {"name": "Ada Buyer", "country": "US",
                     "city": "New York", "line1": "1 Main Street"},
         "items": [{"product_name": "Tea", "variant_sku": "TEA-1",
                    "product_id": "product-1", "qty": 2,
                    "unit_price_cents": 500}]}


async def _complete_context(tenant_id, lines):
    assert tenant_id == "tenant-a"
    enriched = [{**line, "unit_weight_g": 100,
                 "country_of_origin": "CN", "hs_code": "0902.10"}
                for line in lines]
    return ({"tenant_id": tenant_id, "trade_name": "Acme Export"},
            enriched, [])


@pytest.mark.parametrize("kind", sorted(td.ORDER_DOCUMENTS))
@pytest.mark.asyncio
async def test_order_document_types(monkeypatch, kind):
    async def detail(source_id, tenant_id):
        assert tenant_id == "tenant-a"
        return dict(ORDER)
    async def shipments(tenant_id, **kwargs):
        return {"shipments": [{"tracking_no": "YT123", "carrier": "yunexpress"}]}
    monkeypatch.setattr(td.erp_order_client, "order_detail", detail)
    monkeypatch.setattr(td.erp_order_client, "list_shipments", shipments)
    monkeypatch.setattr(td, "_commerce_context", _complete_context)
    result = await td.preview(None, "tenant-a", kind, "order", "order-1")
    assert result["document_type"] == kind
    assert result["ready"] is True
    assert result["source_no"] == "SHOP-1"
    assert result["data"]["document_number_basis"] == "SHOP-1"
    assert result["status"] in {"draft", "pending_external"}
    assert len(result["snapshot_digest"]) == 64
    assert result["html"].startswith("<!doctype html>")


@pytest.mark.asyncio
async def test_shipping_document_reports_missing_authoritative_tracking(monkeypatch):
    async def detail(*args): return dict(ORDER)
    async def shipments(*args, **kwargs): return {"shipments": [{"tracking_no": ""}]}
    monkeypatch.setattr(td.erp_order_client, "order_detail", detail)
    monkeypatch.setattr(td.erp_order_client, "list_shipments", shipments)
    monkeypatch.setattr(td, "_commerce_context", _complete_context)
    result = await td.preview(
        None, "tenant-a", "shipping_document", "order", "order-1")
    assert result["ready"] is False
    assert result["status"] == "incomplete"
    assert result["missing_fields"] == [
        "shipments[0].carrier", "shipments[0].tracking_no"]


@pytest.mark.asyncio
async def test_wrong_source_type_rejected():
    with pytest.raises(HTTPException) as exc:
        await td.source_snapshot(None, "tenant-a", "commercial_invoice",
                                 "purchase_order", "x")
    assert exc.value.status_code == 422


def test_render_html_escapes_owner_data():
    payload = {"title": "Commercial Invoice", "document_number_basis": "<x>",
               "lines": [{"product_name": "<script>", "qty": 1}]}
    rendered = td.render_html(payload)
    assert "<script>" not in rendered
    assert "&lt;script&gt;" in rendered


def test_digest_is_canonical():
    assert td._digest({"a": 1, "b": 2}) == td._digest({"b": 2, "a": 1})


def test_pdf_is_valid_and_contains_no_html():
    row = ErpTradeDocument(document_type="commercial_invoice",
                           document_no="CI-1", status="draft", version=1,
                           source_type="order", source_id="o1",
                           snapshot_digest="a" * 64, snapshot_json={})
    value = _pdf(row)
    assert value.startswith(b"%PDF-1.4")
    assert value.endswith(b"%%EOF\n")
    assert b"<html" not in value


def test_all_nine_document_types_present():
    assert len(td.DOCUMENT_TYPES) == 9
    assert "purchase_contract" in td.DOCUMENT_TYPES


def test_serialize_never_returns_idempotency_key():
    row = ErpTradeDocument(id="d1", document_type="packing_list",
                           document_no="PL-1", source_type="order",
                           source_id="o1", version=1, status="draft",
                           snapshot_digest="b" * 64, source_updated_at="",
                           idempotency_key="secret-key", snapshot_json={},
                           rendered_html="")
    result = td.serialize(row, detail=True)
    assert "idempotency_key" not in result
    assert result["data"] == {}
    assert "fields" not in result
    assert result["status"] == "incomplete"
    assert result["missing_fields"]


@pytest.mark.asyncio
async def test_create_rejects_incomplete_source_without_writing(monkeypatch):
    snapshot = {
        "source_type": "order", "source_id": "order-1",
        "source_updated_at": "2026-09-04T00:00:00Z",
        "merchant": {"trade_name": "Acme Export"},
        "order": {**ORDER, "address": {"country": "US"}},
    }

    async def fake_snapshot(*args, **kwargs):
        return snapshot

    monkeypatch.setattr(td, "source_snapshot", fake_snapshot)

    class DB:
        added = False
        committed = False

        async def scalar(self, query):
            return None

        def add(self, row):
            self.added = True

        async def commit(self):
            self.committed = True

    db = DB()
    with pytest.raises(HTTPException) as exc:
        await td.create(
            db, "tenant-a", "user-a", document_type="commercial_invoice",
            source_type="order", source_id="order-1",
            idempotency_key="incomplete-1")
    assert exc.value.status_code == 409
    assert exc.value.detail["code"] == "trade_document_incomplete"
    assert "order.address.name" in exc.value.detail["missing_fields"]
    assert db.added is False
    assert db.committed is False


def test_nine_type_requirement_matrix_is_fail_closed_and_complete():
    order = {
        **ORDER,
        "items": [{**ORDER["items"][0], "unit_weight_g": 100,
                   "country_of_origin": "CN", "hs_code": "0902.10"}],
    }
    base = {
        "source_type": "order", "source_id": "order-1",
        "source_updated_at": "2026-09-04T00:00:00Z",
        "merchant": {"trade_name": "Acme Export"},
        "order": order,
        "lines": order["items"], "currency": "USD",
        "shipments": [{"carrier": "yunexpress", "tracking_no": "YT123"}],
        "packaging": {"package_count": 1, "net_weight_g": 200},
    }
    for document_type in sorted(td.ORDER_DOCUMENTS):
        assert td.missing_fields(document_type, base) == [], document_type
    purchase = {
        "source_type": "purchase_order", "source_id": "po-1",
        "source_updated_at": "2026-09-04T00:00:00Z",
        "merchant": {"trade_name": "Acme Import"},
        "purchase_order": {"po_no": "PO-1", "total_cents": 1000,
                           "supplier": {"name": "Tea Farm", "country": "CN",
                                        "payment_terms": "Net30"}},
        "currency": "USD",
        "lines": [{"product_name": "Tea", "qty": 2,
                   "unit_price_cents": 500, "country_of_origin": "CN"}],
    }
    assert td.missing_fields("purchase_contract", purchase) == []
    assert td.missing_fields("certificate_of_origin", purchase) == []
    assert set(td.SOURCE_TYPES_BY_DOCUMENT) == set(td.DOCUMENT_TYPES)


@pytest.mark.asyncio
async def test_commerce_context_uses_tenant_scoped_catalog_facts(monkeypatch):
    async def shop(tenant_id):
        return {"store_name": "Acme Export", "store_slug": "acme",
                "status": "active"}

    async def products(product_ids):
        return {
            "product-1": SimpleNamespace(
                id="product-1", tenant_id="tenant-a", name="Tea",
                weight_g=80),
            "cross-tenant": SimpleNamespace(
                id="cross-tenant", tenant_id="tenant-b", name="Wrong",
                weight_g=999),
        }

    async def variants(**kwargs):
        assert kwargs["tenant_id"] == "tenant-a"
        assert kwargs["include_inactive"] is True
        return [{"id": "variant-1", "tenant_id": "tenant-a",
                 "product_id": "product-1", "sku": "TEA-1",
                 "weight_g": 120}]

    monkeypatch.setattr(td.platform_client, "seller_shop_by_tenant", shop)
    monkeypatch.setattr(td.catalog_client, "products_brief", products)
    monkeypatch.setattr(td.catalog_client, "variants", variants)
    merchant, lines, warnings = await td._commerce_context(
        "tenant-a", [{"product_id": "product-1", "variant_id": "variant-1",
                      "qty": 2}])
    assert merchant["trade_name"] == "Acme Export"
    assert lines[0]["product_name"] == "Tea"
    assert lines[0]["variant_sku"] == "TEA-1"
    assert lines[0]["unit_weight_g"] == 120
    assert warnings == []


def test_frontend_create_contract_allows_missing_idempotency_key():
    request = CreateDocumentIn(document_type="commercial_invoice",
                               source_type="shop_order",
                               source_id="SHOP-20260904-LONG-EXTERNAL-REFERENCE-123456789")
    assert request.idempotency_key == ""
    assert request.source_type == "shop_order"


def test_frontend_source_reference_bound_is_128():
    assert DocumentIn(document_type="packing_list", source_type="shop_order",
                      source_id="x" * 128).source_id == "x" * 128
