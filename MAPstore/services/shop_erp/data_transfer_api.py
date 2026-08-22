"""批次 D · D6 数据迁入迁出与站点绑定 HTTP 薄封装。"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field

from MAPstore.runtime.auth import AuthContext, get_auth, require_role
from app.infra.db import get_db_for
from app.infra.db_bindings import ERP
from MAPstore.services.shop_erp.data_transfer import (
    bind_site, default_site_for_shop, export_entities, import_products)


router = APIRouter(prefix="/v1/erp/data-transfer",
                   tags=["shop-erp-data-transfer"])
get_db_erp = get_db_for(ERP)
_admin = require_role("owner", "admin", "operator", "manager")


class ImportIn(BaseModel):
    shop_id: str = ""
    source: str = "csv"
    rows: list[dict] = Field(default_factory=list)


class ExportIn(BaseModel):
    shop_id: str = ""
    entity_type: str = "products"
    format: str = "json"
    version: str = "v1"


class BindSiteIn(BaseModel):
    shop_id: str
    site_id: str
    is_default: bool = False


@router.post("/import")
async def import_data(req: ImportIn, auth: AuthContext = Depends(_admin),
                      db=Depends(get_db_erp)):
    try:
        batch = await import_products(
            db, tenant_id=auth.tenant_id, shop_id=req.shop_id,
            source=req.source, rows=req.rows)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    await db.commit()
    return {"ok": True, "batch_id": batch.id, "status": batch.status,
            "succeeded_rows": batch.succeeded_rows,
            "failed_rows": batch.failed_rows,
            "error_report": batch.error_report}


@router.post("/export")
async def export_data(req: ExportIn, auth: AuthContext = Depends(_admin),
                      db=Depends(get_db_erp)):
    try:
        job = await export_entities(
            db, tenant_id=auth.tenant_id, shop_id=req.shop_id,
            entity_type=req.entity_type, fmt=req.format, version=req.version)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    await db.commit()
    return {"ok": True, "job_id": job.id, "status": job.status,
            "file_key": job.file_key, "row_count": job.row_count}


@router.post("/bind-site")
async def bind_shop_site(req: BindSiteIn,
                         auth: AuthContext = Depends(_admin),
                         db=Depends(get_db_erp)):
    try:
        row = await bind_site(
            db, tenant_id=auth.tenant_id, shop_id=req.shop_id,
            site_id=req.site_id, is_default=req.is_default)
    except ValueError as exc:
        raise HTTPException(404, str(exc)) from exc
    await db.commit()
    return {"ok": True, "binding_id": row.id}


@router.get("/default-site/{shop_id}")
async def get_default_site(shop_id: str, auth: AuthContext = Depends(get_auth),
                           db=Depends(get_db_erp)):
    return {"site_id": await default_site_for_shop(
        db, tenant_id=auth.tenant_id, shop_id=shop_id)}
