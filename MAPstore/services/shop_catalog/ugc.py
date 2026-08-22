"""C6 评价 UGC 服务层：图评 / Q&A / 评价邀请。"""
from datetime import datetime

from sqlalchemy import select

from MAPstore.backend.domain.c6_ugc_models import (
    ProductAnswer, ProductQuestion, ReviewInviteOutbox)
from MAPstore.backend.domain.catalog_models import ProductReview


MAX_REVIEW_PHOTOS = 6


def validate_review_photos(photos) -> list[str]:
    """图评最多 6 张 URL，非法长度抛 ValueError。"""
    if photos is None:
        return []
    photos = list(photos)
    if len(photos) > MAX_REVIEW_PHOTOS:
        raise ValueError(f"review photos must be at most {MAX_REVIEW_PHOTOS}")
    for url in photos:
        if not isinstance(url, str) or not url.strip():
            raise ValueError("review photo must be a non-empty URL")
    return [url.strip() for url in photos]


def public_review(review: ProductReview) -> dict:
    """审核通过前不公开图片。"""
    data = {
        "id": review.id, "rating": review.rating, "title": review.title,
        "body": review.body, "display_name": review.display_name,
        "created_at": review.created_at.isoformat()
        if review.created_at else None,
    }
    if review.status == "published":
        data["photos"] = list(review.photos or [])
    else:
        data["photos"] = []
    return data


async def create_product_question(db, *, tenant_id: str, product_id: str,
                                  user_id: str, question: str,
                                  status: str = "pending"):
    question = (question or "").strip()
    if not question:
        raise ValueError("question cannot be empty")
    obj = ProductQuestion(tenant_id=tenant_id, product_id=product_id,
                          user_id=user_id, question=question, status=status)
    db.add(obj)
    await db.flush()
    return obj


async def set_question_status(db, *, tenant_id: str, question_id: str,
                              status: str):
    if status not in ("pending", "published", "rejected"):
        raise ValueError(f"unknown question status: {status}")
    obj = await db.scalar(select(ProductQuestion).where(
        ProductQuestion.tenant_id == tenant_id,
        ProductQuestion.id == question_id))
    if obj is None:
        raise ValueError("question not found")
    obj.status = status
    await db.flush()
    return obj


async def create_product_answer(db, *, tenant_id: str, question_id: str,
                                product_id: str | None = None,
                                user_id: str, body: str,
                                role: str = "merchant",
                                status: str = "pending"):
    body = (body or "").strip()
    if not body:
        raise ValueError("answer cannot be empty")
    if role not in ("merchant", "buyer"):
        raise ValueError("role must be merchant or buyer")
    question = await db.scalar(select(ProductQuestion).where(
        ProductQuestion.tenant_id == tenant_id,
        ProductQuestion.id == question_id))
    if question is None:
        raise ValueError("question not found")
    product_id = question.product_id
    existing = await db.scalar(select(ProductAnswer).where(
        ProductAnswer.tenant_id == tenant_id,
        ProductAnswer.question_id == question_id,
        ProductAnswer.user_id == user_id))
    if existing:
        existing.body = body
        existing.role = role
        existing.status = status
        await db.flush()
        return existing
    obj = ProductAnswer(tenant_id=tenant_id, question_id=question_id,
                        product_id=product_id, user_id=user_id, body=body,
                        role=role, status=status)
    db.add(obj)
    await db.flush()
    return obj


async def set_answer_status(db, *, tenant_id: str, answer_id: str,
                            status: str):
    if status not in ("pending", "published", "rejected"):
        raise ValueError(f"unknown answer status: {status}")
    obj = await db.scalar(select(ProductAnswer).where(
        ProductAnswer.tenant_id == tenant_id, ProductAnswer.id == answer_id))
    if obj is None:
        raise ValueError("answer not found")
    obj.status = status
    await db.flush()
    return obj


async def public_qa(db, *, tenant_id: str, product_id: str) -> dict:
    """公开 Q&A：只返回已发布问题和回答。"""
    questions = (await db.scalars(select(ProductQuestion).where(
        ProductQuestion.tenant_id == tenant_id,
        ProductQuestion.product_id == product_id,
        ProductQuestion.status == "published")
        .order_by(ProductQuestion.created_at.desc()))).all()
    q_ids = [q.id for q in questions]
    answers = []
    if q_ids:
        rows = (await db.scalars(select(ProductAnswer).where(
            ProductAnswer.tenant_id == tenant_id,
            ProductAnswer.question_id.in_(q_ids),
            ProductAnswer.status == "published")
            .order_by(ProductAnswer.created_at))).all()
        by_q = {}
        for a in rows:
            by_q.setdefault(a.question_id, []).append(a)
        answers = rows
    return {
        "questions": [{
            "id": q.id,
            "question": q.question,
            "created_at": q.created_at.isoformat(),
            "answers": [{
                "id": a.id,
                "body": a.body,
                "role": a.role,
                "created_at": a.created_at.isoformat(),
            } for a in [
                row for row in answers if row.question_id == q.id]],
        } for q in questions],
    }
