"""批次 D · D6 数据迁入迁出与站点绑定 HTTP 薄封装。"""
from fastapi import APIRouter, Depends, Header, HTTPException
from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select

from MAPstore.runtime.auth import AuthContext, get_auth, require_role
from MAPstore.core.database import get_db_for
from MAPstore.core.db_bindings import ERP
from MAPstore.core.object_storage import object_storage
from MAPstore.backend.domain.d6_data_transfer import DataExportJob
from MAPstore.backend.domain.d6_data_transfer import DataImportBatch
from MAPstore.backend.domain.erp_models import ErpChannelConnection
from MAPstore.services.shop_erp.connectors import (
    channel_kind, connector_runtime_status)
from MAPstore.services.shop_erp.data_transfer import (
    apply_import_products, bind_site, default_site_for_shop, export_entities,
    import_products, preview_import_products)
from MAPstore.services.shop_erp.audit import record_audit


router = APIRouter(prefix="/v1/erp/data-transfer",
                   tags=["shop-erp-data-transfer"])
get_db_erp = get_db_for(ERP)
_admin = require_role("owner", "admin", "operator", "manager")


async def _require_verified_connector(db, *, tenant_id: str, source: str) -> None:
    """Gate remote product pulls on a real, verified tenant connection.

    Pasted JSON/CSV is an explicit user payload and follows the normal preview
    validation path.  An empty payload, however, tells the service to contact
    the provider, so it must not bypass the channel status screen merely
    because a process-wide credential happens to exist.
    """
    source = (source or "").strip().lower()
    if channel_kind(source) not in {"supply", "external"}:
        return
    runtime = connector_runtime_status(source)
    if runtime["availability"] != "ready":
        raise HTTPException(409, str(runtime["reason"]))
    row = await db.scalar(select(ErpChannelConnection).where(
        ErpChannelConnection.tenant_id == tenant_id,
        ErpChannelConnection.channel == source))
    if row is None or row.status != "connected":
        raise HTTPException(409,
                            "source connector is not verified; configure and sync it first")


class ImportIn(BaseModel):
    shop_id: str = ""
    source: str = "csv"
    rows: list[dict] = Field(default_factory=list)


class ImportPreviewIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    shop_id: str = ""
    source: str = "csv"
    rows: list[dict] = Field(default_factory=list, max_length=500)
    update_existing: bool = False
    operation_key: str = Field("", max_length=128)


class ImportApplyIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    batch_id: str = Field("", max_length=36)
    # preview_id/apply_operation_key are retained as explicit compatibility
    # names for the first UI contract; unknown fields remain rejected.
    preview_id: str = Field("", max_length=36)
    preview_token: str = Field("", min_length=1, max_length=128)
    input_digest: str = Field("", min_length=0, max_length=64)
    operation_key: str = Field("", max_length=128)
    apply_operation_key: str = Field("", max_length=128)

    @model_validator(mode="after")
    def _require_preview_id(self):
        if not (self.batch_id or self.preview_id):
            raise ValueError("batch_id is required")
        return self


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


@router.post("/import/preview")
async def preview_import_data(
        req: ImportPreviewIn, auth: AuthContext = Depends(_admin),
        db=Depends(get_db_erp),
        idempotency_key: str | None = Header(default=None,
                                              alias="Idempotency-Key")):
    key = (req.operation_key or idempotency_key or "").strip()
    if not key:
        raise HTTPException(422, "operation_key or Idempotency-Key is required")
    if not req.rows:
        await _require_verified_connector(
            db, tenant_id=auth.tenant_id, source=req.source)
    try:
        result = await preview_import_products(
            db, tenant_id=auth.tenant_id, shop_id=req.shop_id,
            source=req.source, rows=req.rows, auth=auth,
            update_existing=req.update_existing, operation_key=key)
    except ValueError as exc:
        raise HTTPException(422, str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(503, "source or catalog service unavailable") from exc
    record_audit(db, auth, action="product.import.preview",
                 entity_type="data_import_batch", entity_id=result["batch_id"],
                 metadata={"source": result.get("source"),
                           "input_digest": result.get("input_digest"),
                           "rows": len(result.get("rows", []))})
    await db.commit()
    return {"ok": True, **result}


@router.post("/import/apply")
async def apply_import_data(req: ImportApplyIn,
                            auth: AuthContext = Depends(_admin),
                            db=Depends(get_db_erp),
                            idempotency_key: str | None = Header(default=None,
                                                                  alias="Idempotency-Key")):
    key = (req.operation_key or req.apply_operation_key or idempotency_key or "").strip()
    if not key:
        raise HTTPException(422, "operation_key or Idempotency-Key is required")
    try:
        result = await apply_import_products(
            db, tenant_id=auth.tenant_id, batch_id=req.batch_id or req.preview_id,
            preview_token=req.preview_token, input_digest=req.input_digest,
            operation_key=key)
    except LookupError as exc:
        raise HTTPException(404, "import preview not found") from exc
    except ValueError as exc:
        raise HTTPException(409, str(exc)) from exc
    record_audit(db, auth, action="product.import.apply",
                 entity_type="data_import_batch",
                 entity_id=req.batch_id or req.preview_id,
                 metadata={"status": result.get("status"),
                           "succeeded": result.get("succeeded", 0),
                           "failed": result.get("failed", 0)})
    await db.commit()
    return {"ok": result.get("status") == "succeeded", **result}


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
            "error_report": batch.error_report,
            "input_digest": batch.input_digest,
            "preview_expires_at": batch.preview_expires_at}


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
