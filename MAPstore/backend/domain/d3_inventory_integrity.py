"""二期批次 D · D3 库存完整性：预售 / 缺货登记 / 批次效期。"""
from datetime import datetime

from sqlalchemy import (Boolean, DateTime, Integer, String, Text, JSON,
                        UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column

from thor_platform.db_base import Base, now, uid


class ErpPresaleWindow(Base):
    """预售可售窗口：窗口内可售，窗口外不可卖。"""
    __tablename__ = "erp_presale_windows"
    __table_args__ = (
        UniqueConstraint("tenant_id", "product_id", "variant_id",
                         name="uq_erp_presale_windows_product_variant"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    variant_id: Mapped[str] = mapped_column(String(36), default="")
    starts_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ends_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    sellable: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ErpBackorder(Base):
    """缺货登记：可售库存不足时落单，后续补货通知/履约。"""
    __tablename__ = "erp_backorders"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    variant_id: Mapped[str] = mapped_column(String(36), default="")
    qty: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(16), default="pending",
                                        index=True)
    # pending / fulfilled / cancelled
    user_id: Mapped[str] = mapped_column(String(36), default="")
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ErpInventoryLot(Base):
    """批次/效期库存：按批号出库，FIFO 优先最早到期。"""
    __tablename__ = "erp_inventory_lots"
    __table_args__ = (
        UniqueConstraint("tenant_id", "lot_no",
                         name="uq_erp_inventory_lots_tenant_lot"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    variant_id: Mapped[str] = mapped_column(String(36), default="")
    warehouse_id: Mapped[str] = mapped_column(String(36), default="", server_default="")
    received_qty: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    source_lot_no: Mapped[str] = mapped_column(String(64), default="", server_default="")
    lot_no: Mapped[str] = mapped_column(String(64))
    qty: Mapped[int] = mapped_column(Integer, default=0)
    locked_qty: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                        nullable=True)
    received_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ErpLotAllocation(Base):
    __tablename__ = 'erp_lot_allocations'
    __table_args__ = (UniqueConstraint('tenant_id', 'ref_id', name='uq_erp_lot_allocation_ref'),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    ref_id: Mapped[str] = mapped_column(String(128))
    product_id: Mapped[str] = mapped_column(String(36))
    variant_id: Mapped[str] = mapped_column(String(36), default='')
    warehouse_id: Mapped[str] = mapped_column(String(36), default='')
    qty: Mapped[int] = mapped_column(Integer)
    state: Mapped[str] = mapped_column(String(16), default='allocated')
    rows: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
