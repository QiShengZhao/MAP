"""二期批次 D · D6 数据迁入迁出与多站点绑定。"""
from datetime import datetime

from sqlalchemy import (Boolean, DateTime, Integer, JSON, String, Text,
                        UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column

from app.infra.db_base import Base, now, uid


class DataImportBatch(Base):
    """Shopify/Amazon/CSV 批量导入任务。"""
    __tablename__ = "data_import_batches"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    shop_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    source: Mapped[str] = mapped_column(String(24), default="csv")
    # shopify / amazon / csv
    status: Mapped[str] = mapped_column(String(24), default="pending",
                                        index=True)
    total_rows: Mapped[int] = mapped_column(Integer, default=0)
    succeeded_rows: Mapped[int] = mapped_column(Integer, default=0)
    failed_rows: Mapped[int] = mapped_column(Integer, default=0)
    error_report: Mapped[list] = mapped_column(JSON, default=list)
    result_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ProductImportRef(Base):
    """导入幂等引用：source + external_id → product_id。"""
    __tablename__ = "product_import_refs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "source", "external_id",
                         name="uq_product_import_refs_tenant_source_external"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    source: Mapped[str] = mapped_column(String(24))
    external_id: Mapped[str] = mapped_column(String(128))
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class DataExportJob(Base):
    """全量导出任务：商品/订单/客户，JSON/CSV，版本化。"""
    __tablename__ = "data_export_jobs"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    shop_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    entity_type: Mapped[str] = mapped_column(String(16), default="products")
    # products / orders / customers
    format: Mapped[str] = mapped_column(String(8), default="json")
    version: Mapped[str] = mapped_column(String(16), default="v1")
    status: Mapped[str] = mapped_column(String(24), default="pending",
                                        index=True)
    file_key: Mapped[str] = mapped_column(String(255), default="")
    row_count: Mapped[int] = mapped_column(Integer, default=0)
    result_json: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ShopSiteBinding(Base):
    """店铺与独立站站点绑定，支持一个 shop_id 对应多个站点。"""
    __tablename__ = "shop_site_bindings"
    __table_args__ = (
        UniqueConstraint("tenant_id", "shop_id", "site_id",
                         name="uq_shop_site_bindings_shop_site"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    shop_id: Mapped[str] = mapped_column(String(36), index=True)
    site_id: Mapped[str] = mapped_column(String(36), index=True)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
