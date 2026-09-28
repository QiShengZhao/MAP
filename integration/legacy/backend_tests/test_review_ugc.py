"""C6 评价 UGC：图评、Q&A、评价邀请幂等。"""
import pytest
from sqlalchemy import select

from MAPstore.backend.domain.c6_ugc_models import (
    ProductAnswer, ProductQuestion, ReviewInviteOutbox)
from MAPstore.backend.domain.catalog_models import Product, ProductReview
from MAPstore.backend.domain.commerce_order_models import Order, OrderItem
from MAPstore.services.shop_catalog.ugc import (
    MAX_REVIEW_PHOTOS, create_product_answer, create_product_question,
    public_qa, public_review, validate_review_photos)
from MAPstore.services.shop_catalog.internal_api import (
    ReviewInvitesIn,
    review_invites,
)

pytestmark = pytest.mark.asyncio

TENANT = "tenant-c6"


def test_review_photos_max_and_nonempty():
    with pytest.raises(ValueError):
        validate_review_photos(["a"] * (MAX_REVIEW_PHOTOS + 1))
    with pytest.raises(ValueError):
        validate_review_photos([""])
    assert validate_review_photos([" a ", "b"]) == ["a", "b"]


def test_public_review_hides_photos_until_published():
    review = ProductReview(photos=["p1"], status="pending")
    assert public_review(review)["photos"] == []
    review.status = "published"
    assert public_review(review)["photos"] == ["p1"]


async def test_question_hidden_until_published(db_session):
    q = await create_product_question(
        db_session, tenant_id=TENANT, product_id="p1", user_id="u1",
        question="size?")
    payload = await public_qa(db_session, tenant_id=TENANT, product_id="p1")
    assert payload["questions"] == []
    q.status = "published"
    await db_session.flush()
    payload = await public_qa(db_session, tenant_id=TENANT, product_id="p1")
    assert len(payload["questions"]) == 1


async def test_merchant_answer_publish(db_session):
    q = await create_product_question(
        db_session, tenant_id=TENANT, product_id="p1", user_id="u1",
        question="size?", status="published")
    a = await create_product_answer(
        db_session, tenant_id=TENANT, question_id=q.id, product_id="p1",
        user_id="merchant1", body="M", role="merchant", status="published")
    payload = await public_qa(db_session, tenant_id=TENANT, product_id="p1")
    assert payload["questions"][0]["answers"][0]["body"] == "M"


async def test_answer_uses_question_product_and_ignores_client_product(
        db_session):
    q = await create_product_question(
        db_session, tenant_id=TENANT, product_id="real-product",
        user_id="u1", question="size?", status="published")
    answer = await create_product_answer(
        db_session, tenant_id=TENANT, question_id=q.id, product_id="",
        user_id="merchant1", body="M", role="merchant", status="published")
    assert answer.product_id == "real-product"


async def test_review_invite_emitted_once_per_item(db_session):
    order = Order(tenant_id=TENANT, seller_tenant_id=TENANT, user_id="u1",
                  order_no="SHOP-C6", total_cents=1000)
    db_session.add(order)
    await db_session.flush()
    item = OrderItem(tenant_id=TENANT, order_id=order.id, product_id="p1",
                     qty=1, unit_price_cents=1000)
    db_session.add(item)
    await db_session.flush()
    request = ReviewInvitesIn(
        order={"id": order.id, "tenant_id": order.tenant_id,
               "seller_tenant_id": order.seller_tenant_id,
               "user_id": order.user_id},
        items=[{"id": item.id, "product_id": item.product_id}])
    first = await review_invites(request, db_session)
    second = await review_invites(request, db_session)
    assert first["written"] == 1
    assert second["written"] == 0
    outbox = (await db_session.scalars(select(ReviewInviteOutbox).where(
        ReviewInviteOutbox.tenant_id == TENANT))).all()
    assert len(outbox) == 1
