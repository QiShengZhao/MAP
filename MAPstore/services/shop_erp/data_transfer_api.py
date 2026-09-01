"""批次 D · D6 数据迁入迁出与站点绑定 HTTP 薄封装。"""
from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select

from MAPstore.runtime.auth import AuthContext, get_auth, require_role
from app.infra.db import get_db_for
from app.infra.db_bindings import ERP
from app.infra.object_storage import object_storage
from MAPstore.backend.domain.d6_data_transfer import DataExportJob
from MAPstore.backend.domain.d6_data_transfer import DataImportBatch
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
    if batch.status == "failed":
        upstream = any("catalog import failed" in str(item.get("error", ""))
                       for item in (batch.error_report or []))
        raise HTTPException(503 if upstream else 422,
                            "catalog unavailable" if upstream else
                            "all import rows were rejected")
    return {"ok": batch.status == "succeeded", "batch_id": batch.id,
            "status": batch.status,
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
    if job.status == "failed":
        raise HTTPException(503, job.error or "export failed")
    return {"ok": True, "job_id": job.id, "status": job.status,
            "file_key": job.file_key, "row_count": job.row_count}


@router.get("/imports/{batch_id}")
async def import_status(batch_id: str, auth: AuthContext = Depends(_admin),
                        db=Depends(get_db_erp)):
    batch = await db.scalar(select(DataImportBatch).where(
        DataImportBatch.id == batch_id,
        DataImportBatch.tenant_id == auth.tenant_id))
    if batch is None:
        raise HTTPException(404, "import batch not found")
    return {"batch_id": batch.id, "status": batch.status,
            "total_rows": batch.total_rows,
            "succeeded_rows": batch.succeeded_rows,
            "failed_rows": batch.failed_rows,
            "error_report": batch.error_report}


@router.get("/exports/{job_id}")
async def export_status(job_id: str, auth: AuthContext = Depends(_admin),
                        db=Depends(get_db_erp)):
    job = await db.scalar(select(DataExportJob).where(
        DataExportJob.id == job_id,
        DataExportJob.tenant_id == auth.tenant_id))
    if job is None:
        raise HTTPException(404, "export not found")
    return {"job_id": job.id, "status": job.status,
            "entity_type": job.entity_type, "format": job.format,
            "row_count": job.row_count, "file_key": job.file_key,
            "error": job.error, "metadata": job.result_json or {}}


@router.get("/exports/{job_id}/download")
async def download_export(job_id: str, auth: AuthContext = Depends(_admin),
                          db=Depends(get_db_erp)):
    job = await db.scalar(select(DataExportJob).where(
        DataExportJob.id == job_id,
        DataExportJob.tenant_id == auth.tenant_id))
    if job is None:
        raise HTTPException(404, "export not found")
    if job.status != "succeeded" or not job.file_key:
        raise HTTPException(409, "export is not ready")
    try:
        url = await object_storage.presigned_url(job.file_key, expires=300)
    except Exception as exc:
        raise HTTPException(503, "export storage unavailable") from exc
    return {"job_id": job.id, "file_key": job.file_key,
            "expires_in": 300, "url": url,
            "sha256": (job.result_json or {}).get("sha256", "")}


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
