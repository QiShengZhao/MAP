from datetime import datetime

from MAPstore.backend.domain.catalog_models import ProductReview
from MAPstore.backend.domain.commerce_order_models import Order
from MAPstore.services.shop_catalog.platform_admin_api import _review_public
from MAPstore.services.shop_order.internal_api import _order_has_payment_fact
from integration.legacy.routes_platform_commerce import _is_platform_review_write


def test_platform_review_public_snapshot_contains_tenant_and_real_review_audit_fields():
    now = datetime.utcnow()
    review = ProductReview(
        id="review-1", tenant_id="merchant-a", product_id="product-1",
        rating=5, title="title", body="body", display_name="Buyer",
        status="published", reviewed_by="platform-user", created_at=now,
        updated_at=now,
    )
    snapshot = _review_public(review)
    assert snapshot["tenant_id"] == "merchant-a"
    assert snapshot["reviewed_by"] == "platform-user"
    assert snapshot["reviewed_at"] == now.isoformat()


def test_platform_review_write_allowlist_is_narrow():
    assert _is_platform_review_write("/v1/platform/reviews/review-1/moderate", "POST")
    assert not _is_platform_review_write("/v1/platform/reviews/review-1", "GET")
    assert not _is_platform_review_write("/v1/platform/reviews/review-1/moderate", "GET")
    assert not _is_platform_review_write("/v1/platform/reviews/review-1/delete", "POST")


def test_verified_purchase_requires_order_payment_fact():
    assert _order_has_payment_fact(Order(status="paid"))
    assert _order_has_payment_fact(Order(status="delivered"))
    assert not _order_has_payment_fact(Order(status="pending_payment"))
