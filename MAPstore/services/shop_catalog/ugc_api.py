"""C6 评价 UGC HTTP 薄封装。"""
from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select

from MAPstore.runtime.auth import AuthContext, get_auth, require_role
from MAPstore.backend.domain.c6_ugc_models import ProductQuestion
from MAPstore.backend.domain.catalog_models import Product
from MAPstore.core.database import get_db_for
from MAPstore.core.db_bindings import CATALOG
from MAPstore.services.shop_catalog.ugc import (
    create_product_answer, create_product_question, public_qa,
    set_answer_status, set_question_status, validate_review_photos)
from MAPstore.services.shop_common import resolve_shop_id


get_db_catalog = get_db_for(CATALOG)
_admin = require_role("owner", "admin", "operator", "manager")

public_router = APIRouter(prefix="/v1/shop/ugc", tags=["shop-ugc"])
erp_router = APIRouter(prefix="/v1/erp/ugc", tags=["shop-erp-ugc"])


class QuestionIn(BaseModel):
    product_id: str
    question: str = Field(min_length=1)
    shop: str | None = Field(None, max_length=128)


class AnswerIn(BaseModel):
    question_id: str
    body: str = Field(min_length=1)


class StatusIn(BaseModel):
    status: str


class ReviewPhotosIn(BaseModel):
    photos: list = Field(default_factory=list)


@public_router.get("/products/{product_id}/qa")
async def get_public_qa(product_id: str,
                        shop: str | None = Query(None),
                        db=Depends(get_db_catalog)):
    tenant_id = await resolve_shop_id(db, shop)
    return await public_qa(db, tenant_id=tenant_id, product_id=product_id)


@public_router.post("/questions")
async def ask_question(req: QuestionIn,
                       auth: AuthContext = Depends(get_auth),
                       db=Depends(get_db_catalog)):
    tenant_id = await resolve_shop_id(db, req.shop)
    product = await db.get(Product, req.product_id)
    if not product or product.tenant_id != tenant_id or not product.active:
        raise HTTPException(404, "product not found")
    try:
        q = await create_product_question(
            db, tenant_id=tenant_id, product_id=req.product_id,
            user_id=auth.user_id, question=req.question)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    await db.commit()
    return {"id": q.id, "status": q.status}


@public_router.post("/answers")
async def answer_question(req: AnswerIn,
                          auth: AuthContext = Depends(get_auth),
                          db=Depends(get_db_catalog)):
    # Questions are owned by the shop selected when they were created.  A
    # buyer's account tenant is not necessarily that shop tenant (for example
    # a buyer can ask about the platform shop while registered elsewhere), so
    # using auth.tenant_id here makes a just-created question impossible to
    # answer.  Resolve the opaque question id first, then keep the service
    # layer's tenant-scoped lookup and answer uniqueness checks intact.
    question = await db.scalar(select(ProductQuestion).where(
        ProductQuestion.id == req.question_id))
    if question is None:
        raise HTTPException(422, "question not found")
    try:
        a = await create_product_answer(
            db, tenant_id=question.tenant_id, question_id=req.question_id,
            user_id=auth.user_id, body=req.body, role="buyer")
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    await db.commit()
    return {"id": a.id, "status": a.status}


@public_router.post("/reviews/validate-photos")
async def validate_photos(req: ReviewPhotosIn,
                          auth: AuthContext = Depends(get_auth)):
    try:
        photos = validate_review_photos(req.photos)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    return {"ok": True, "count": len(photos)}


@erp_router.patch("/questions/{question_id}")
async def moderate_question(question_id: str, req: StatusIn,
                            auth: AuthContext = Depends(_admin),
                            db=Depends(get_db_catalog)):
    try:
        q = await set_question_status(db, tenant_id=auth.tenant_id,
                                      question_id=question_id, status=req.status)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    await db.commit()
    return {"id": q.id, "status": q.status}


@erp_router.patch("/answers/{answer_id}")
async def moderate_answer(answer_id: str, req: StatusIn,
                          auth: AuthContext = Depends(_admin),
                          db=Depends(get_db_catalog)):
    try:
        a = await set_answer_status(db, tenant_id=auth.tenant_id,
                                    answer_id=answer_id, status=req.status)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    await db.commit()
    return {"id": a.id, "status": a.status}
