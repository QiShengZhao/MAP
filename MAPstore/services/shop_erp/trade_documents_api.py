"""ERP foreign-trade document API."""
from __future__ import annotations

import io
import json
import re

from fastapi import APIRouter, Depends, HTTPException, Query
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select

from MAPstore.core.database import get_db_for
from MAPstore.core.db_bindings import ERP
from MAPstore.backend.domain.erp_models import ErpTradeDocument
from MAPstore.runtime.auth import AuthContext, get_auth, require_role
from MAPstore.services.shop_erp import trade_documents as service

router = APIRouter(prefix="/v1/erp/trade-documents", tags=["shop-erp-trade-documents"])
get_db = get_db_for(ERP)
operator = require_role("owner", "admin", "operator", "manager")


class DocumentIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    document_type: str = Field(min_length=1, max_length=40)
    source_type: str = Field(min_length=1, max_length=24)
    source_id: str = Field(min_length=1, max_length=128)


class CreateDocumentIn(DocumentIn):
    idempotency_key: str = Field(default="", max_length=128)


async def _row(db, tenant_id: str, document_id: str) -> ErpTradeDocument:
    row = await db.scalar(select(ErpTradeDocument).where(
        ErpTradeDocument.id == document_id,
        ErpTradeDocument.tenant_id == tenant_id))
    if not row:
        raise HTTPException(404, "trade document not found")
    return row


@router.get("")
async def list_documents(document_type: str = "", source_type: str = "",
                         source_id: str = "", status: str = "",
                         limit: int = Query(20, ge=1, le=200),
                         offset: int = Query(0, ge=0), db=Depends(get_db),
                         auth: AuthContext = Depends(get_auth)):
    filters = [ErpTradeDocument.tenant_id == auth.tenant_id]
    for column, value in ((ErpTradeDocument.document_type, document_type),
                          (ErpTradeDocument.source_type, service.normalize_source_type(source_type)),
                          (ErpTradeDocument.source_id, source_id),
                          (ErpTradeDocument.status, status)):
        if value:
            filters.append(column == value)
    total = int(await db.scalar(select(func.count()).select_from(
        ErpTradeDocument).where(*filters)) or 0)
    rows = (await db.scalars(select(ErpTradeDocument).where(*filters)
            .order_by(ErpTradeDocument.created_at.desc())
            .offset(offset).limit(limit))).all()
    return {"items": [service.serialize(row) for row in rows],
            "total": total, "limit": limit, "offset": offset}


@router.post("/preview")
async def preview_document(req: DocumentIn, db=Depends(get_db),
                           auth: AuthContext = Depends(operator)):
    return await service.preview(db, auth.tenant_id, req.document_type,
                                 req.source_type, req.source_id)


@router.post("")
async def create_document(req: CreateDocumentIn, db=Depends(get_db),
                          auth: AuthContext = Depends(operator)):
    idempotency_key = req.idempotency_key or (
        f"ui:{req.document_type}:{req.source_type}:{req.source_id}")
    row = await service.create(db, auth.tenant_id, auth.user_id,
                               document_type=req.document_type,
                               source_type=req.source_type,
                               source_id=req.source_id,
                               idempotency_key=idempotency_key)
    return service.serialize(row, detail=True)


@router.get("/{document_id}")
async def document_detail(document_id: str, db=Depends(get_db),
                          auth: AuthContext = Depends(get_auth)):
    return service.serialize(
        await _row(db, auth.tenant_id, document_id), detail=True)


def _pdf(row: ErpTradeDocument) -> bytes:
    """Build a dependency-free, valid one-page PDF for print/download."""
    values = (service.DOCUMENT_TYPES[row.document_type], row.document_no,
              f"Status: {row.status}", f"Version: {row.version}",
        f"Source: {service.public_source_type(row.source_type)} {row.source_id}",
              f"Snapshot SHA-256: {row.snapshot_digest}")
    def literal(value: str) -> str:
        safe = value.encode("ascii", "replace").decode()
        return safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
    commands = ["BT", "/F1 12 Tf", "45 800 Td"]
    for index, value in enumerate(values):
        if index:
            commands.append("0 -22 Td")
        commands.append(f"({literal(value)}) Tj")
    commands.append("ET")
    stream = "\n".join(commands).encode("ascii")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 5 0 R >> >> /Contents 4 0 R >>",
        b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = io.BytesIO(); out.write(b"%PDF-1.4\n")
    offsets = [0]
    for number, obj in enumerate(objects, 1):
        offsets.append(out.tell())
        out.write(f"{number} 0 obj\n".encode()); out.write(obj); out.write(b"\nendobj\n")
    xref = out.tell(); out.write(f"xref\n0 {len(objects)+1}\n".encode())
    out.write(b"0000000000 65535 f \n")
    for offset in offsets[1:]:
        out.write(f"{offset:010d} 00000 n \n".encode())
    out.write(f"trailer << /Size {len(objects)+1} /Root 1 0 R >>\nstartxref\n{xref}\n%%EOF\n".encode())
    return out.getvalue()


@router.get("/{document_id}/download")
async def download_document(document_id: str,
                            format: str = Query("pdf", pattern="^(pdf|html|json)$"),
                            db=Depends(get_db), auth: AuthContext = Depends(get_auth)):
    row = await _row(db, auth.tenant_id, document_id)
    fields = service.missing_fields(row.document_type, row.snapshot_json or {})
    if fields:
        raise service.incomplete_error(fields)
    filename = re.sub(r"[^A-Za-z0-9_.-]", "_", row.document_no)
    if format == "json":
        body = json.dumps(service.serialize(row, detail=True), ensure_ascii=False,
                          indent=2).encode()
        media, suffix = "application/json", "json"
    elif format == "html":
        body, media, suffix = row.rendered_html.encode(), "text/html; charset=utf-8", "html"
    else:
        body, media, suffix = _pdf(row), "application/pdf", "pdf"
    return Response(body, media_type=media, headers={
        "Content-Disposition": f'attachment; filename="{filename}.{suffix}"',
        "X-Content-Type-Options": "nosniff"})
