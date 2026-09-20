"""ERP 独立数据模型（对标店小秘的一站式电商运营服务）。

设计约定：
- ERP 独立逻辑数据库，全部表带 tenant_id，表名 erp_* 前缀，RLS 租户隔离兜底
  （迁移 0030 建表后执行 RLS_SQL 自动补齐策略）。ERP 不依赖交易域会话。
- 对 products / orders / shipments 只做**弱引用**（存 id 不建外键），
  跨域解耦：ERP 是运营视角，商品/订单是交易域事实，两域互不拥有；
  商品、订单和身份通过内部 RPC/事件或本地快照消费。
- 商品主档（价格/库存/安全库存）仍在 Product / ProductVariant；
  ERP 只存运营扩展属性（采购价/条码/供应商/多仓库存/任务轨迹）。
"""
from datetime import datetime

from sqlalchemy import (Boolean, CheckConstraint, DateTime, Index, Integer,
                        JSON, String, Text, UniqueConstraint, text)
from sqlalchemy.orm import Mapped, mapped_column

from thor_platform.db_base import Base, now, uid


class ErpSupplier(Base):
    """供应商档案：智能采购与采购单的来源方。"""
    __tablename__ = "erp_suppliers"
    __table_args__ = (UniqueConstraint("tenant_id", "name"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(128))
    contact_person: Mapped[str] = mapped_column(String(64), default="")
    phone: Mapped[str] = mapped_column(String(32), default="")
    email: Mapped[str] = mapped_column(String(255), default="")
    country: Mapped[str] = mapped_column(String(64), default="")
    source_channel: Mapped[str] = mapped_column(String(32), default="manual")
    external_id: Mapped[str] = mapped_column(String(128), default="")
    # 结算账期：Net30 / Net60 / 预付 / 货到付款
    payment_terms: Mapped[str] = mapped_column(String(32), default="Net30")
    rating: Mapped[int] = mapped_column(Integer, default=0)      # 0-5
    active: Mapped[bool] = mapped_column(default=True)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ErpProductExtra(Base):
    """商品 ERP 扩展属性（product_id 弱引用 products.id，一商品一行）。"""
    __tablename__ = "erp_product_extras"
    __table_args__ = (UniqueConstraint("tenant_id", "product_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    barcode: Mapped[str] = mapped_column(String(64), default="")
    purchase_price_cents: Mapped[int] = mapped_column(Integer, default=0)
    supplier_id: Mapped[str] = mapped_column(String(36), default="")   # 弱引用
    # 来源渠道与地址（数据采集/搬家的溯源）
    source_channel: Mapped[str] = mapped_column(String(32), default="self")
    source_url: Mapped[str] = mapped_column(String(512), default="")
    tags: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ErpWarehouse(Base):
    """仓库：国内仓 / 目的国海外仓。"""
    __tablename__ = "erp_warehouses"
    __table_args__ = (UniqueConstraint("tenant_id", "code"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(128))
    code: Mapped[str] = mapped_column(String(32))
    region: Mapped[str] = mapped_column(String(64), default="")   # CN / US / EU ...
    priority: Mapped[int] = mapped_column(Integer, default=0)
    carriers: Mapped[list] = mapped_column(JSON, default=list)
    is_default: Mapped[bool] = mapped_column(default=False)
    active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ErpInventory(Base):
    """仓库 × SKU 库存。variant_id 为空表示无规格商品（库存挂在 Product 主档）。"""
    __tablename__ = "erp_inventory"
    __table_args__ = (
        # 与迁移 0030 落地约束一致：唯一约束 (warehouse_id, product_id, variant_id)
        # （不含 tenant_id；warehouse_id/product_id 均租户内唯一，RLS 已隔离）
        UniqueConstraint("warehouse_id", "product_id", "variant_id",
                         name="uq_erp_inventory_wh_product_variant"),
        Index("ix_erp_inventory_tenant_product", "tenant_id", "product_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    warehouse_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    variant_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    qty: Mapped[int] = mapped_column(Integer, default=0)
    locked_qty: Mapped[int] = mapped_column(Integer, default=0)   # 占用（待发）
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ErpStockMovement(Base):
    """库存流水（出入库审计）。qty 恒为正数，方向由 type 决定：
    in=入库 / out=出库 / adjust=盘点调整 / transfer=调拨 / purchase_in=采购入库 /
    fulfill_out=发货扣减。"""
    __tablename__ = "erp_stock_movements"
    __table_args__ = (
        Index("ix_erp_stock_movements_wh_product",
              "warehouse_id", "product_id", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    type: Mapped[str] = mapped_column(String(24), index=True)
    qty: Mapped[int] = mapped_column(Integer, default=0)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    variant_id: Mapped[str] = mapped_column(String(36), default="")
    warehouse_id: Mapped[str] = mapped_column(String(36), default="")
    from_warehouse_id: Mapped[str] = mapped_column(String(36), default="")
    to_warehouse_id: Mapped[str] = mapped_column(String(36), default="")
    reason: Mapped[str] = mapped_column(String(255), default="")
    ref_id: Mapped[str] = mapped_column(String(64), default="")   # 采购单/批次/订单
    created_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)


class ErpProductImage(Base):
    """商品图册：一商品多图，可设主图、排序、删除（图片本体存 MinIO）。"""
    __tablename__ = "erp_product_images"
    __table_args__ = (Index("ix_erp_product_images_tenant_product",
                            "tenant_id", "product_id", "sort_order"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    image_key: Mapped[str] = mapped_column(String(512), default="")   # MinIO 对象键
    url: Mapped[str] = mapped_column(String(512), default="")         # 回源 URL
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    is_primary: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ErpCollectionTask(Base):
    """数据采集任务：source_channel=self 时从 source_url 解析并创建商品草稿。

    幂等：同一租户同一 source_url 仅允许一条有效任务（部分唯一索引，
    空 URL 不受约束；应用层查重 + 数据库兜底双保险）。
    """
    __tablename__ = "erp_collection_tasks"
    __table_args__ = (
        Index("ix_erp_collection_tasks_tenant_status",
              "tenant_id", "status", "created_at"),
        Index("ix_erp_collection_tasks_tenant_url",
              "tenant_id", "source_url", unique=True,
              postgresql_where=text(
                  "source_url != '' AND status IN "
                  "('pending', 'processing', 'succeeded')"),
              sqlite_where=text(
                  "source_url != '' AND status IN "
                  "('pending', 'processing', 'succeeded')")),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    source_channel: Mapped[str] = mapped_column(String(32), default="self")
    source_url: Mapped[str] = mapped_column(String(512), default="")
    status: Mapped[str] = mapped_column(String(24), default="pending",
                                        index=True)  # pending/processing/succeeded/failed
    product_id: Mapped[str] = mapped_column(String(36), default="")  # 采集成功后落库的商品
    result_json: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ErpMigrationTask(Base):
    """数据搬家任务：把源商品复制到目标分类（自有店铺间搬运）。"""
    __tablename__ = "erp_migration_tasks"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(128), default="")
    source_product_ids: Mapped[list] = mapped_column(JSON, default=list)
    target_category_id: Mapped[str] = mapped_column(String(36), default="")
    status: Mapped[str] = mapped_column(String(24), default="pending",
                                        index=True)
    migrated_count: Mapped[int] = mapped_column(Integer, default=0)
    result_json: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ErpListingTask(Base):
    """刊登上货任务：target_channel=self 时对自有店铺商品执行上架/更新/下架。"""
    __tablename__ = "erp_listing_tasks"
    __table_args__ = (
        Index("ix_erp_listing_tasks_tenant_status",
              "tenant_id", "status", "created_at"),
        Index("ix_erp_listing_tasks_tenant_product_action",
              "tenant_id", "product_id", "action", unique=True,
              postgresql_where=text(
                  "status IN ('pending', 'processing', 'succeeded')"),
              sqlite_where=text(
                  "status IN ('pending', 'processing', 'succeeded')")),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    target_channel: Mapped[str] = mapped_column(String(32), default="self")
    action: Mapped[str] = mapped_column(String(16), default="publish")
    # publish / update / unpublish
    plan_time: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(24), default="pending",
                                        index=True)
    # pending/processing/succeeded/failed/cancelled
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=3)
    last_started_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                               nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                          nullable=True)
    result_json: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ErpChannelListing(Base):
    """商品在各销售渠道的当前发布状态，而不是一次性任务历史。"""
    __tablename__ = "erp_channel_listings"
    __table_args__ = (
        UniqueConstraint("tenant_id", "product_id", "channel"),
        Index("ix_erp_channel_listings_tenant_status",
              "tenant_id", "status", "updated_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    channel: Mapped[str] = mapped_column(String(32), default="self")
    status: Mapped[str] = mapped_column(String(24), default="draft",
                                        index=True)
    external_id: Mapped[str] = mapped_column(String(128), default="")
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                              nullable=True)
    last_error: Mapped[str] = mapped_column(Text, default="")
    metadata_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ErpOutboxEvent(Base):
    """业务事务内写入、后台可靠发布的 ERP 领域事件。"""
    __tablename__ = "erp_outbox_events"
    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key"),
        Index("ix_erp_outbox_events_status_available",
              "status", "available_at", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    event_type: Mapped[str] = mapped_column(String(64), index=True)
    aggregate_type: Mapped[str] = mapped_column(String(64), default="")
    aggregate_id: Mapped[str] = mapped_column(String(64), default="")
    idempotency_key: Mapped[str] = mapped_column(String(255))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    # 引发这件事的请求（B8-2）。空 = 无关联记录（后台任务、存量行）——
    # 不在写入时编一个随机值：那会让「同一次请求」的语义失真。
    trace_id: Mapped[str] = mapped_column(String(64), default="")
    status: Mapped[str] = mapped_column(String(24), default="pending",
                                        index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=12)
    available_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    locked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    published_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                          nullable=True)
    # 三期 3A1-2：Kafka sink（domain-events topic）独立位点。与上面的
    # Redis 路径（status/attempts/available_at/published_at）完全隔离——
    # Kafka 失败不改这些字段,也不影响 Redis 重试;这一列只在 Kafka 侧真正
    # 发送成功时才写。None = 尚未双写到 Kafka（可能是 flag 关、可能是还在
    # 排队重试）。见 MAPstore/services/shop_erp/events.py 的 Kafka sink 小节。
    kafka_published_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True)
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ErpAuditEvent(Base):
    """ERP 高风险操作审计：操作者、对象、前后快照和结果。"""
    __tablename__ = "erp_audit_events"
    __table_args__ = (Index("ix_erp_audit_events_tenant_created",
                            "tenant_id", "created_at"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    actor_id: Mapped[str] = mapped_column(String(36), index=True)
    # 批次 D · D5：审计必须能区分人 / agent，不能混在同一 actor 空间。
    actor_kind: Mapped[str] = mapped_column(String(16), default="user")
    action: Mapped[str] = mapped_column(String(64), index=True)
    entity_type: Mapped[str] = mapped_column(String(64), default="")
    entity_id: Mapped[str] = mapped_column(String(64), default="")
    before_json: Mapped[dict] = mapped_column(JSON, default=dict)
    after_json: Mapped[dict] = mapped_column(JSON, default=dict)
    metadata_json: Mapped[dict] = mapped_column(JSON, default=dict)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                  index=True)


class ErpChannelConnection(Base):
    """销售渠道连接配置与能力声明；密钥不落普通业务表。"""
    __tablename__ = "erp_channel_connections"
    __table_args__ = (UniqueConstraint("tenant_id", "channel"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    channel: Mapped[str] = mapped_column(String(32))
    provider: Mapped[str] = mapped_column(String(64), default="")
    display_name: Mapped[str] = mapped_column(String(128), default="")
    status: Mapped[str] = mapped_column(String(24), default="not_configured",
                                        index=True)
    capabilities: Mapped[dict] = mapped_column(JSON, default=dict)
    config_json: Mapped[dict] = mapped_column(JSON, default=dict)
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                           nullable=True)
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ErpReplenishmentPlan(Base):
    """可审批、可追踪的补货计划，不把 AI 建议直接等同于采购单。"""
    __tablename__ = "erp_replenishment_plans"
    __table_args__ = (Index("ix_erp_replenishment_plans_tenant_status",
                            "tenant_id", "status", "created_at"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    variant_id: Mapped[str] = mapped_column(String(36), default="")
    status: Mapped[str] = mapped_column(String(24), default="draft",
                                        index=True)
    recommended_qty: Mapped[int] = mapped_column(Integer, default=0)
    available_stock: Mapped[int] = mapped_column(Integer, default=0)
    reserved_stock: Mapped[int] = mapped_column(Integer, default=0)
    on_order: Mapped[int] = mapped_column(Integer, default=0)
    forecast_daily: Mapped[float] = mapped_column(default=0)
    reorder_point: Mapped[int] = mapped_column(Integer, default=0)
    confidence: Mapped[float] = mapped_column(default=0)
    reason: Mapped[str] = mapped_column(Text, default="")
    source_json: Mapped[dict] = mapped_column(JSON, default=dict)
    purchase_order_id: Mapped[str] = mapped_column(String(36), default="")
    supplier_offer_id: Mapped[str] = mapped_column(String(36), default="")
    supplier_score: Mapped[float] = mapped_column(default=0)
    supplier_reason: Mapped[str] = mapped_column(Text, default="")
    approved_by: Mapped[str] = mapped_column(String(36), default="")
    approved_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                          nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ErpSourceSnapshot(Base):
    """供应源商品原始快照：1688/Alibaba/工厂/批发商统一入口。"""
    __tablename__ = "erp_source_snapshots"
    __table_args__ = (
        UniqueConstraint("tenant_id", "source_channel", "external_product_id",
                         "snapshot_hash"),
        Index("ix_erp_source_snapshots_tenant_source",
              "tenant_id", "source_channel", "captured_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    source_channel: Mapped[str] = mapped_column(String(32), index=True)
    external_product_id: Mapped[str] = mapped_column(String(128), index=True)
    offer_id: Mapped[str] = mapped_column(String(128), default="")
    seller_id: Mapped[str] = mapped_column(String(128), default="")
    source_url: Mapped[str] = mapped_column(String(1024), default="")
    snapshot_hash: Mapped[str] = mapped_column(String(128))
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(24), default="captured",
                                        index=True)
    product_id: Mapped[str] = mapped_column(String(36), default="")
    captured_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                  index=True)


class ErpSupplierOffer(Base):
    """同一商品在不同供应商/来源的报价、MOQ、交期和库存。"""
    __tablename__ = "erp_supplier_offers"
    __table_args__ = (
        UniqueConstraint("tenant_id", "source_channel", "external_product_id",
                         "offer_id", "external_sku"),
        Index("ix_erp_supplier_offers_tenant_product",
              "tenant_id", "product_id", "status"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    supplier_id: Mapped[str] = mapped_column(String(36), default="")
    source_channel: Mapped[str] = mapped_column(String(32), index=True)
    seller_id: Mapped[str] = mapped_column(String(128), default="")
    external_product_id: Mapped[str] = mapped_column(String(128), index=True)
    offer_id: Mapped[str] = mapped_column(String(128), default="")
    external_sku: Mapped[str] = mapped_column(String(128), default="")
    product_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    variant_id: Mapped[str] = mapped_column(String(36), default="")
    title: Mapped[str] = mapped_column(String(255), default="")
    unit_cost_cents: Mapped[int] = mapped_column(Integer, default=0)
    shipping_cost_cents: Mapped[int] = mapped_column(Integer, default=0)
    tax_cost_cents: Mapped[int] = mapped_column(Integer, default=0)
    landed_cost_cents: Mapped[int] = mapped_column(Integer, default=0)
    fx_rate_to_usd: Mapped[float] = mapped_column(default=1)
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    moq: Mapped[int] = mapped_column(Integer, default=1)
    lead_time_days: Mapped[int] = mapped_column(Integer, default=0)
    available_qty: Mapped[int] = mapped_column(Integer, default=0)
    quality_score: Mapped[float] = mapped_column(default=0)
    source_url: Mapped[str] = mapped_column(String(1024), default="")
    status: Mapped[str] = mapped_column(String(24), default="active",
                                        index=True)
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                   onupdate=now)


class ErpSupplierOfferPrice(Base):
    """供应商报价历史，用于识别涨价、降价和利润风险。"""
    __tablename__ = "erp_supplier_offer_prices"
    __table_args__ = (Index("ix_erp_supplier_offer_prices_offer_time",
                            "offer_id", "captured_at"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    offer_id: Mapped[str] = mapped_column(String(36), index=True)
    unit_cost_cents: Mapped[int] = mapped_column(Integer, default=0)
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    source_hash: Mapped[str] = mapped_column(String(128), default="")
    captured_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                  index=True)


class ErpAgentRun(Base):
    """一次可审计、可恢复的 ERP Agent 执行。"""
    __tablename__ = "erp_agent_runs"
    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key"),
        Index("ix_erp_agent_runs_tenant_status", "tenant_id", "status",
              "created_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    agent_type: Mapped[str] = mapped_column(String(64), index=True)
    status: Mapped[str] = mapped_column(String(32), default="planned",
                                        index=True)
    intent: Mapped[str] = mapped_column(Text, default="")
    idempotency_key: Mapped[str] = mapped_column(String(255), default="")
    requested_by: Mapped[str] = mapped_column(String(36), default="")
    input_json: Mapped[dict] = mapped_column(JSON, default=dict)
    plan_json: Mapped[dict] = mapped_column(JSON, default=dict)
    output_json: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str] = mapped_column(Text, default="")
    duration_ms: Mapped[int] = mapped_column(Integer, default=0)
    planner_used: Mapped[bool] = mapped_column(default=False)
    fallback_used: Mapped[bool] = mapped_column(default=True)
    planner_meta: Mapped[dict] = mapped_column(JSON, default=dict)
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                           nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ErpAgentAction(Base):
    """Agent 调用的单个受控工具动作。"""
    __tablename__ = "erp_agent_actions"
    __table_args__ = (
        Index("ix_erp_agent_actions_run_created", "run_id", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    run_id: Mapped[str] = mapped_column(String(36), index=True)
    tool_name: Mapped[str] = mapped_column(String(96), index=True)
    risk_level: Mapped[str] = mapped_column(String(16), default="low")
    status: Mapped[str] = mapped_column(String(24), default="proposed",
                                        index=True)
    requires_approval: Mapped[bool] = mapped_column(default=False)
    idempotency_key: Mapped[str] = mapped_column(String(255), default="")
    input_json: Mapped[dict] = mapped_column(JSON, default=dict)
    output_json: Mapped[dict] = mapped_column(JSON, default=dict)
    error: Mapped[str] = mapped_column(Text, default="")
    started_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    completed_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                           nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ErpAgentApproval(Base):
    """高风险 Agent 动作的人审记录。"""
    __tablename__ = "erp_agent_approvals"
    __table_args__ = (Index("ix_erp_agent_approvals_tenant_status",
                            "tenant_id", "status", "created_at"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    run_id: Mapped[str] = mapped_column(String(36), index=True)
    action_id: Mapped[str] = mapped_column(String(36), index=True)
    status: Mapped[str] = mapped_column(String(16), default="pending",
                                        index=True)
    requested_by: Mapped[str] = mapped_column(String(36), default="")
    reviewed_by: Mapped[str] = mapped_column(String(36), default="")
    reason: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                          nullable=True)


class ErpAgentMemory(Base):
    """Agent 的租户级长期记忆，按供应源/卖家作用域隔离。"""
    __tablename__ = "erp_agent_memories"
    __table_args__ = (Index("ix_erp_agent_memories_scope_time",
                            "tenant_id", "agent_type", "scope_key",
                            "created_at"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    agent_type: Mapped[str] = mapped_column(String(64), index=True)
    scope_key: Mapped[str] = mapped_column(String(255), index=True)
    memory_type: Mapped[str] = mapped_column(String(32), default="observation")
    content_json: Mapped[dict] = mapped_column(JSON, default=dict)
    importance: Mapped[int] = mapped_column(Integer, default=1)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ErpPurchaseOrder(Base):
    """采购单：智能采购建议 → 生成采购单 → 收货入库联动库存。"""
    __tablename__ = "erp_purchase_orders"
    __table_args__ = (
        Index("ix_erp_purchase_orders_tenant_status",
              "tenant_id", "status", "created_at"),
        CheckConstraint(
            "currency IS NULL OR "
            "(length(currency) = 3 AND currency = upper(currency))",
            name="ck_erp_purchase_orders_currency_alpha3"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    po_no: Mapped[str] = mapped_column(String(32), unique=True)   # PO- 前缀
    supplier_id: Mapped[str] = mapped_column(String(36), default="")
    supplier_offer_id: Mapped[str] = mapped_column(String(36), default="")
    status: Mapped[str] = mapped_column(String(24), default="draft")
    supplier_status: Mapped[str] = mapped_column(String(24), default="draft")
    # draft/issued/received/partial/cancelled
    expected_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    total_cents: Mapped[int] = mapped_column(Integer, default=0)
    # NULL 是「未提供」而不是 USD；外贸单据会据此 fail closed。
    currency: Mapped[str | None] = mapped_column(String(3), nullable=True,
                                                  default=None)
    note: Mapped[str] = mapped_column(Text, default="")
    issued_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    confirmed_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                          nullable=True)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                          nullable=True)
    received_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                         nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ErpPurchaseReconciliation(Base):
    """采购订单与供应商发票的金额对账记录。"""
    __tablename__ = "erp_purchase_reconciliations"
    __table_args__ = (
        UniqueConstraint("tenant_id", "invoice_no"),
        Index("ix_erp_purchase_reconciliations_tenant_status",
              "tenant_id", "status", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    purchase_order_id: Mapped[str] = mapped_column(String(36), index=True)
    invoice_no: Mapped[str] = mapped_column(String(128))
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    order_amount_cents: Mapped[int] = mapped_column(Integer, default=0)
    invoice_amount_cents: Mapped[int] = mapped_column(Integer, default=0)
    variance_cents: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(24), default="pending",
                                        index=True)
    note: Mapped[str] = mapped_column(Text, default="")
    matched_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                        nullable=True)
    approved_by: Mapped[str] = mapped_column(String(36), default="")
    approved_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                          nullable=True)
    paid_by: Mapped[str] = mapped_column(String(36), default="")
    paid_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    due_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ErpPurchaseShipment(Base):
    """供应商采购发货单与物流轨迹。"""
    __tablename__ = "erp_purchase_shipments"
    __table_args__ = (
        UniqueConstraint("tenant_id", "tracking_no"),
        Index("ix_erp_purchase_shipments_tenant_status",
              "tenant_id", "status", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    purchase_order_id: Mapped[str] = mapped_column(String(36), index=True)
    carrier: Mapped[str] = mapped_column(String(64), default="")
    tracking_no: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(24), default="in_transit",
                                        index=True)
    shipped_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                           nullable=True)
    track17_number: Mapped[str] = mapped_column(String(128), default="")
    tracking_status: Mapped[str] = mapped_column(String(32), default="")
    tracking_events: Mapped[list] = mapped_column(JSON, default=list)
    last_polled_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                             nullable=True)
    last_error: Mapped[str] = mapped_column(Text, default="")
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ErpPurchaseReturn(Base):
    """采购退供记录，明细数量与库存反向流水保持一致。"""
    __tablename__ = "erp_purchase_returns"
    __table_args__ = (
        UniqueConstraint("tenant_id", "return_no"),
        Index("ix_erp_purchase_returns_tenant_order",
              "tenant_id", "purchase_order_id", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    purchase_order_id: Mapped[str] = mapped_column(String(36), index=True)
    return_no: Mapped[str] = mapped_column(String(40))
    status: Mapped[str] = mapped_column(String(24), default="completed")
    reason: Mapped[str] = mapped_column(Text, default="")
    items_json: Mapped[list] = mapped_column(JSON, default=list)
    total_cents: Mapped[int] = mapped_column(Integer, default=0)
    created_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ErpPurchaseInspection(Base):
    """采购收货质检记录，保存批次和序列号溯源。"""
    __tablename__ = "erp_purchase_inspections"
    __table_args__ = (Index("ix_erp_purchase_inspections_tenant_item",
                             "tenant_id", "purchase_item_id", "created_at"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    purchase_order_id: Mapped[str] = mapped_column(String(36), index=True)
    purchase_item_id: Mapped[str] = mapped_column(String(36), index=True)
    status: Mapped[str] = mapped_column(String(16), default="accepted")
    received_qty: Mapped[int] = mapped_column(Integer, default=0)
    accepted_qty: Mapped[int] = mapped_column(Integer, default=0)
    rejected_qty: Mapped[int] = mapped_column(Integer, default=0)
    lot_no: Mapped[str] = mapped_column(String(128), default="")
    serial_numbers: Mapped[list] = mapped_column(JSON, default=list)
    note: Mapped[str] = mapped_column(Text, default="")
    inspected_by: Mapped[str] = mapped_column(String(36), default="")
    inspected_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ErpSupplierWebhookEvent(Base):
    """供应商 webhook 事件幂等记录。"""
    __tablename__ = "erp_supplier_webhook_events"
    __table_args__ = (
        UniqueConstraint("tenant_id", "supplier_id", "event_id"),
        Index("ix_erp_supplier_webhook_events_tenant_status",
              "tenant_id", "status", "received_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    supplier_id: Mapped[str] = mapped_column(String(36), index=True)
    event_id: Mapped[str] = mapped_column(String(128))
    event_type: Mapped[str] = mapped_column(String(64), default="")
    payload_json: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(24), default="received",
                                        index=True)
    received_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                           nullable=True)


class ErpPurchaseItem(Base):
    """采购单明细。received_qty 用于收货入库（可分批）。"""
    __tablename__ = "erp_purchase_items"
    __table_args__ = (Index("ix_erp_purchase_items_po", "purchase_order_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    purchase_order_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    variant_id: Mapped[str] = mapped_column(String(36), default="")
    qty: Mapped[int] = mapped_column(Integer, default=0)
    unit_price_cents: Mapped[int] = mapped_column(Integer, default=0)
    received_qty: Mapped[int] = mapped_column(Integer, default=0)
    accepted_qty: Mapped[int] = mapped_column(Integer, default=0)
    rejected_qty: Mapped[int] = mapped_column(Integer, default=0)
    returned_qty: Mapped[int] = mapped_column(Integer, default=0)


class ErpTradeDocument(Base):
    """Versioned foreign-trade document snapshot.

    Orders and carrier shipments remain Order-owned; purchase orders remain
    ERP-owned.  This row is an immutable-at-generation presentation snapshot,
    not a second mutable source of commerce or tracking facts.
    """
    __tablename__ = "erp_trade_documents"
    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key",
                         name="uq_erp_trade_documents_tenant_idempotency"),
        UniqueConstraint("tenant_id", "document_type", "source_type",
                         "source_id", "version",
                         name="uq_erp_trade_documents_source_version"),
        Index("ix_erp_trade_documents_tenant_created",
              "tenant_id", "created_at"),
        Index("ix_erp_trade_documents_tenant_source",
              "tenant_id", "source_type", "source_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    document_type: Mapped[str] = mapped_column(String(40), index=True)
    source_type: Mapped[str] = mapped_column(String(24), index=True)
    source_id: Mapped[str] = mapped_column(String(128), index=True)
    document_no: Mapped[str] = mapped_column(String(64), index=True)
    version: Mapped[int] = mapped_column(Integer, default=1)
    status: Mapped[str] = mapped_column(String(16), default="draft", index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    source_updated_at: Mapped[str] = mapped_column(String(64), default="")
    snapshot_digest: Mapped[str] = mapped_column(String(64))
    snapshot_json: Mapped[dict] = mapped_column(JSON, default=dict)
    rendered_html: Mapped[str] = mapped_column(Text, default="")
    created_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ErpSupplierFollowUpTask(Base):
    """供应商跟进任务：连接未配置时停在 awaiting_connector。"""
    __tablename__ = "erp_supplier_follow_up_tasks"
    __table_args__ = (
        UniqueConstraint("tenant_id", "run_id"),
        Index("ix_erp_supplier_follow_up_tasks_tenant_status",
              "tenant_id", "status", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    run_id: Mapped[str] = mapped_column(String(36), index=True)
    purchase_order_id: Mapped[str] = mapped_column(String(36), index=True)
    supplier_id: Mapped[str] = mapped_column(String(36), default="")
    provider: Mapped[str] = mapped_column(String(32), default="manual")
    status: Mapped[str] = mapped_column(String(24), default="queued",
                                        index=True)
    attempts: Mapped[int] = mapped_column(Integer, default=0)
    max_attempts: Mapped[int] = mapped_column(Integer, default=5)
    available_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    request_json: Mapped[dict] = mapped_column(JSON, default=dict)
    result_json: Mapped[dict] = mapped_column(JSON, default=dict)
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ErpFulfillmentBatch(Base):
    """打单发货批次：把多笔已支付订单归入一批，统一打单、发货。"""
    __tablename__ = "erp_fulfillment_batches"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(128), default="")
    carrier: Mapped[str] = mapped_column(String(64), default="")
    status: Mapped[str] = mapped_column(String(24), default="draft")
    # draft/printed/booked/booking_partial/booking_failed/processing/
    # shipped/partial/cancelled.  The booking_* states are label-acquisition
    # outcomes; ``partial`` remains reserved for a real partial handover.
    order_count: Mapped[int] = mapped_column(Integer, default=0)
    print_count: Mapped[int] = mapped_column(Integer, default=0)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ErpFulfillmentItem(Base):
    """批次内订单明细（order_id 弱引用 orders.id）。"""
    __tablename__ = "erp_fulfillment_items"
    __table_args__ = (Index("ix_erp_fulfillment_items_batch", "batch_id"),
                      Index("ix_erp_fulfillment_items_order", "order_id"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    batch_id: Mapped[str] = mapped_column(String(36), index=True)
    order_id: Mapped[str] = mapped_column(String(36), index=True)
    order_no: Mapped[str] = mapped_column(String(32), default="")
    status: Mapped[str] = mapped_column(String(24), default="pending")
    # pending/printed/booked/booking_failed/shipping/shipped/cancelled
    tracking_no: Mapped[str] = mapped_column(String(128), default="")
    carrier: Mapped[str] = mapped_column(String(64), default="")  # 订单级承运商
    # 订单规则在建批次时把决定固化到行上；之后即便规则被编辑，已经打印的
    # 批次也不会在发货瞬间换仓/换物流。空值表示该批次由人工指定或走动态
    # 库存路由兜底。
    routing_rule_id: Mapped[str] = mapped_column(String(36), default="",
                                                  index=True)
    warehouse_id: Mapped[str] = mapped_column(String(36), default="",
                                               index=True)
    shipped_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # ---- 行级拣配（二期批次 B · B2-4）----
    # 空 order_item_id ＝整单——存量行与「不指定行」的批次都是这个形态，
    # 此时 qty 无意义。指定行时一行一条，拣货单据此打印「拣哪几件」。
    # B2-3 的发货子集来自请求体；这两列让**建批次时**就把意图落库，仓库照单
    # 拣货、发货调用不必再重述一遍——两处各说一套正是错发的来源。
    order_item_id: Mapped[str] = mapped_column(String(36), default="")
    qty: Mapped[int] = mapped_column(Integer, default=0)


class ErpFulfillmentRule(Base):
    """订单物流/分仓规则：优先级最小且首个命中的规则生效。

    条件与动作都限制在可审计的白名单内；规则只在建履约批次时求值，命中结果
    随 ``ErpFulfillmentItem`` 固化，避免规则更新改变已进入仓库作业的订单。主
    承运商不可用时，会按 ``fallback_carrier_ids`` 的稳定顺序选择第一个可用通道。
    """
    __tablename__ = "erp_fulfillment_rules"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name",
                         name="uq_erp_fulfillment_rules_tenant_name"),
        Index("ix_erp_fulfillment_rules_tenant_priority",
              "tenant_id", "enabled", "priority", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(128))
    priority: Mapped[int] = mapped_column(Integer, default=100)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    conditions_json: Mapped[dict] = mapped_column(JSON, default=dict)
    carrier_id: Mapped[str] = mapped_column(String(36), default="")
    # 主通道不可用时按给定顺序尝试。这里只存租户内 Carrier UUID，不存密钥
    # 或承运商的 API 请求体；渠道可用性由 ERP 服务的受限环境变量判断。
    fallback_carrier_ids: Mapped[list[str]] = mapped_column(JSON, default=list)
    warehouse_id: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ErpCarrier(Base):
    """物流承运商/渠道主数据：支持多家，打单时订单级分派不同物流商。"""
    __tablename__ = "erp_carriers"
    __table_args__ = (UniqueConstraint("tenant_id", "code",
                                       name="uq_erp_carriers_tenant_code"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    code: Mapped[str] = mapped_column(String(32), default="")  # 业务码（如 SF_INTL）
    name: Mapped[str] = mapped_column(String(128))
    type: Mapped[str] = mapped_column(String(24), default="express")  # express/line/rail/sea/air
    api_type: Mapped[str] = mapped_column(String(32), default="manual")  # manual/17track/4px/yuntu/sf...
    tracking_url: Mapped[str] = mapped_column(Text, default="")  # 查询URL模板，{tracking} 占位
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    config: Mapped[str] = mapped_column(Text, default="")  # JSON 扩展配置
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class ErpWebsiteSite(Base):
    """网站/独立站站点配置（跨境：多语言、多币种、多时区、SEO）。"""
    __tablename__ = "erp_website_sites"
    __table_args__ = (UniqueConstraint("tenant_id", "code",
                                       name="uq_erp_website_sites_tenant_code"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    code: Mapped[str] = mapped_column(String(32), default="")  # 业务码 main/us/eu/jp
    name: Mapped[str] = mapped_column(String(128))
    domain: Mapped[str] = mapped_column(String(255), default="")
    status: Mapped[str] = mapped_column(String(24), default="draft",
                                        index=True)  # draft/published/paused
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    default_locale: Mapped[str] = mapped_column(String(16), default="en")
    locales: Mapped[list] = mapped_column(JSON, default=list)  # en/zh-TW/ko/ja/vi/ar
    currencies: Mapped[list] = mapped_column(JSON, default=list)  # USD/EUR/JPY/KRW/VND/AED
    timezone: Mapped[str] = mapped_column(String(64), default="UTC")
    # SEO 与品牌
    seo_title: Mapped[str] = mapped_column(String(255), default="")
    seo_description: Mapped[str] = mapped_column(Text, default="")
    seo_keywords: Mapped[str] = mapped_column(String(255), default="")
    logo_url: Mapped[str] = mapped_column(String(512), default="")
    favicon_url: Mapped[str] = mapped_column(String(512), default="")
    footer_text: Mapped[str] = mapped_column(Text, default="")
    # 导航菜单与首页轮播（站点级 JSON 配置）
    nav_menus: Mapped[dict] = mapped_column(JSON, default=dict)
    banners: Mapped[list] = mapped_column(JSON, default=list)
    # 主题 token：{primary, font, radius, ...}，前台读取落到 CSS 变量
    theme: Mapped[dict] = mapped_column(JSON, default=dict)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ErpWebsitePage(Base):
    """网站 CMS 页面（首页/关于/条款/帮助/自定义）。"""
    __tablename__ = "erp_website_pages"
    __table_args__ = (UniqueConstraint("tenant_id", "site_id", "slug",
                                       name="uq_erp_website_pages_site_slug"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    site_id: Mapped[str] = mapped_column(String(36), index=True)  # 弱引用
    slug: Mapped[str] = mapped_column(String(128), default="")
    title: Mapped[str] = mapped_column(String(255))
    page_type: Mapped[str] = mapped_column(String(24), default="custom")
    # home/about/terms/help/custom
    content: Mapped[str] = mapped_column(Text, default="")  # Markdown/HTML
    status: Mapped[str] = mapped_column(String(24), default="draft",
                                        index=True)  # draft/published
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    seo_title: Mapped[str] = mapped_column(String(255), default="")
    seo_description: Mapped[str] = mapped_column(Text, default="")
    published_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                           nullable=True)
    # Separate editor and publication counters prevent a draft autosave from
    # mutating a buyer-visible page.  Releases live in C5 storefront tables.
    storefront_draft_revision: Mapped[int] = mapped_column(Integer, default=0)
    storefront_published_revision: Mapped[int] = mapped_column(Integer, default=0)
    storefront_release_counter: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ErpWebsiteI18n(Base):
    """多语言内容条目：站点/页面字段的 6 语种翻译（跨境语言矩阵）。"""
    __tablename__ = "erp_website_i18n"
    __table_args__ = (UniqueConstraint("tenant_id", "site_id", "ref_type",
                                       "ref_id", "locale", "field",
                                       name="uq_erp_website_i18n_ref_locale"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    site_id: Mapped[str] = mapped_column(String(36), index=True)
    ref_type: Mapped[str] = mapped_column(String(16), default="site")
    # site/page
    ref_id: Mapped[str] = mapped_column(String(36), default="")
    field: Mapped[str] = mapped_column(String(32), default="title")
    # title/content/seo_title/seo_description
    locale: Mapped[str] = mapped_column(String(16), default="en")
    value: Mapped[str] = mapped_column(Text, default="")
    translated: Mapped[bool] = mapped_column(Boolean, default=False)
    auto_translated: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ErpChannelStore(Base):
    """跨境销售渠道店铺：同一渠道下可挂多个站点/店铺（渠道×站点矩阵）。"""
    __tablename__ = "erp_channel_stores"
    __table_args__ = (UniqueConstraint("tenant_id", "channel", "store_code",
                                       name="uq_erp_channel_stores_tenant_store"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    channel: Mapped[str] = mapped_column(String(32), index=True)
    # amazon/temu/shopify/tiktok/walmart/ebay...
    store_code: Mapped[str] = mapped_column(String(64), default="")
    store_name: Mapped[str] = mapped_column(String(128))
    region: Mapped[str] = mapped_column(String(32), default="")  # US/EU/JP/KR/VN/AE
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    status: Mapped[str] = mapped_column(String(24), default="active",
                                        index=True)  # active/paused/suspended
    auth_status: Mapped[str] = mapped_column(String(24),
                                             default="not_authorized")
    # not_authorized/authorized/expired
    external_shop_id: Mapped[str] = mapped_column(String(128), default="")
    website_site_id: Mapped[str] = mapped_column(String(36), default="")  # 弱引用
    last_sync_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                           nullable=True)
    last_error: Mapped[str] = mapped_column(Text, default="")
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ErpWebsiteSeo(Base):
    """站点级 SEO 运营配置：核心关键词 / robots 规则 / 结构化数据开关。

    与 erp_website_sites 一对一（site_id 弱引用，一站点一行）。
    """
    __tablename__ = "erp_website_seo"
    __table_args__ = (UniqueConstraint("tenant_id", "site_id",
                                       name="uq_erp_website_seo_tenant_site"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    site_id: Mapped[str] = mapped_column(String(36), index=True)  # 弱引用
    # 核心关键词（运营维护，供内容优化与标题生成参考）
    primary_keywords: Mapped[list] = mapped_column(JSON, default=list)
    # meta robots 指令：index,follow / noindex,nofollow ...
    meta_robots: Mapped[str] = mapped_column(String(64), default="index,follow")
    # 结构化数据开关：Organization/Product/FAQPage/BreadcrumbList/ItemList
    schema_types: Mapped[list] = mapped_column(JSON, default=list)
    # robots.txt 扩展规则：[{"user_agent":"*","disallow":["/checkout/"]}]
    robots_rules: Mapped[list] = mapped_column(JSON, default=list)
    # 品牌与社交（Organization sameAs 数据源，仅配置真实链接）
    brand_name: Mapped[str] = mapped_column(String(128), default="")
    social_links: Mapped[list] = mapped_column(JSON, default=list)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


# ============================================================
# CRM（跨境 B2B 客户管理 + Agent 智能）：联系人 / 互动 / 任务
# ============================================================
class CrmPipeline(Base):
    """Tenant-owned deal pipeline; stages are ordered within a pipeline."""
    __tablename__ = "crm_pipelines"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_crm_pipelines_tenant_name"),
        Index("ix_crm_pipelines_tenant_default", "tenant_id", "is_default"),
        Index(
            "uq_crm_pipelines_tenant_active_default", "tenant_id",
            unique=True,
            postgresql_where=text("is_default AND archived_at IS NULL"),
            sqlite_where=text("is_default = 1 AND archived_at IS NULL"),
        ),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(128), default="")
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    archived_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class CrmPipelineStage(Base):
    """Tenant-owned stage definition, scoped to one pipeline."""
    __tablename__ = "crm_pipeline_stages"
    __table_args__ = (
        UniqueConstraint("tenant_id", "pipeline_id", "key",
                         name="uq_crm_pipeline_stages_tenant_pipeline_key"),
        CheckConstraint("probability_bps >= 0 AND probability_bps <= 10000",
                        name="ck_crm_pipeline_stage_probability"),
        CheckConstraint("closed_state IN ('open', 'won', 'lost')",
                        name="ck_crm_pipeline_stage_closed_state"),
        CheckConstraint(
            "(closed_state = 'open' AND is_closed = false) OR "
            "(closed_state <> 'open' AND is_closed = true)",
            name="ck_crm_pipeline_stage_closed_consistency"),
        CheckConstraint(
            "closed_state <> 'won' OR "
            "(probability_bps = 10000 AND forecast_category = 'closed')",
            name="ck_crm_pipeline_stage_won_semantics"),
        CheckConstraint(
            "closed_state <> 'lost' OR "
            "(probability_bps = 0 AND forecast_category = 'omitted')",
            name="ck_crm_pipeline_stage_lost_semantics"),
        Index("ix_crm_pipeline_stages_tenant_pipeline_order",
              "tenant_id", "pipeline_id", "sort_order", "id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    pipeline_id: Mapped[str] = mapped_column(String(36), index=True)
    key: Mapped[str] = mapped_column(String(32), default="")
    name: Mapped[str] = mapped_column(String(128), default="")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    probability_bps: Mapped[int] = mapped_column(Integer, default=0)
    forecast_category: Mapped[str] = mapped_column(String(16), default="pipeline")
    is_closed: Mapped[bool] = mapped_column(Boolean, default=False)
    closed_state: Mapped[str] = mapped_column(String(8), default="open")
    archived_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class CrmAccount(Base):
    """企业账户（销售 Account），租户内唯一名称。"""
    __tablename__ = "crm_accounts"
    __table_args__ = (UniqueConstraint("tenant_id", "name", name="uq_crm_accounts_tenant_name"),
                      Index("ix_crm_accounts_tenant_owner", "tenant_id", "owner_id"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(160), default="")
    domain: Mapped[str] = mapped_column(String(255), default="")
    industry: Mapped[str] = mapped_column(String(96), default="")
    country: Mapped[str] = mapped_column(String(64), default="")
    owner_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    note: Mapped[str] = mapped_column(Text, default="")
    archived_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class CrmDeal(Base):
    """销售商机；阶段变更由 API append-only 写入历史表。"""
    __tablename__ = "crm_deals"
    __table_args__ = (Index("ix_crm_deals_tenant_stage", "tenant_id", "stage"),
                      Index("ix_crm_deals_tenant_pipeline_stage", "tenant_id", "pipeline_id", "stage"),
                      Index("ix_crm_deals_tenant_owner", "tenant_id", "owner_id"))
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    account_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    contact_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    name: Mapped[str] = mapped_column(String(200), default="")
    pipeline_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    stage: Mapped[str] = mapped_column(String(32), default="qualification", index=True)
    amount_cents: Mapped[int] = mapped_column(Integer, default=0)
    probability_bps: Mapped[int] = mapped_column(Integer, default=0)
    forecast_category: Mapped[str] = mapped_column(String(16), default="pipeline")
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    expected_close_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    outcome_reason: Mapped[str] = mapped_column(String(255), default="")
    owner_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    note: Mapped[str] = mapped_column(Text, default="")
    archived_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class CrmDealStageHistory(Base):
    """商机阶段历史，禁止更新/删除，供漏斗转化分析。"""
    __tablename__ = "crm_deal_stage_history"
    __table_args__ = (
        Index("ix_crm_deal_stage_history_tenant_deal", "tenant_id", "deal_id"),
        Index("ix_crm_deal_stage_history_tenant_pipeline", "tenant_id", "pipeline_id"),
        Index("ix_crm_deal_stage_history_tenant_from_pipeline_stage",
              "tenant_id", "from_pipeline_id", "from_stage"),
        Index("ix_crm_deal_stage_history_tenant_to_pipeline_stage",
              "tenant_id", "to_pipeline_id", "to_stage"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    deal_id: Mapped[str] = mapped_column(String(36), index=True)
    # ``pipeline_id`` remains the destination-pipeline compatibility field.
    # Explicit endpoints preserve cross-pipeline transitions without having
    # to infer the origin from a stage key that may exist in many pipelines.
    pipeline_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    from_pipeline_id: Mapped[str] = mapped_column(String(36), default="")
    to_pipeline_id: Mapped[str] = mapped_column(String(36), default="")
    from_stage: Mapped[str] = mapped_column(String(32), default="")
    to_stage: Mapped[str] = mapped_column(String(32), default="")
    changed_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class CrmContact(Base):
    """客户档案：跨境 B2B 买家 / 采购人。跟随商家租户（卖家视角）。"""
    __tablename__ = "crm_contacts"
    __table_args__ = (
        Index("ix_crm_contacts_tenant_merged_into", "tenant_id",
              "merged_into_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(128), default="")
    company: Mapped[str] = mapped_column(String(160), default="")
    account_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    email: Mapped[str] = mapped_column(String(255), default="")
    phone: Mapped[str] = mapped_column(String(64), default="")
    # 跨境属性：国家 / 语言 / 时区 / 结算币种
    country: Mapped[str] = mapped_column(String(64), default="")
    language: Mapped[str] = mapped_column(String(16), default="en")
    timezone: Mapped[str] = mapped_column(String(48), default="UTC")
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    # 标签 + 分群（运营自由打标；Agent 可建议）
    tags: Mapped[list] = mapped_column(JSON, default=list)
    segment: Mapped[str] = mapped_column(String(48), default="")
    # 交易快照（弱引用 orders，不建外键）
    lifetime_value_cents: Mapped[int] = mapped_column(Integer, default=0)
    order_count: Mapped[int] = mapped_column(Integer, default=0)
    last_order_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    # Agent 产出：健康度（0-100，越低越流失风险）+ 概要
    health_score: Mapped[int] = mapped_column(Integer, default=100)
    ai_summary: Mapped[str] = mapped_column(Text, default="")
    status: Mapped[str] = mapped_column(String(24), default="lead", index=True)
    lead_source: Mapped[str] = mapped_column(String(48), default="")
    owner_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    lifecycle_stage: Mapped[str] = mapped_column(String(32), default="lead", index=True)
    custom_fields: Mapped[dict] = mapped_column(JSON, default=dict)
    note: Mapped[str] = mapped_column(Text, default="")
    archived_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    merged_into_id: Mapped[str | None] = mapped_column(String(36), nullable=True,
                                                       index=False)
    merged_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class CrmPropertyDefinition(Base):
    """Tenant-owned definition for a typed custom contact property."""
    __tablename__ = "crm_property_definitions"
    __table_args__ = (
        UniqueConstraint("tenant_id", "key", name="uq_crm_property_definitions_tenant_key"),
        Index("ix_crm_property_definitions_tenant_status_sort", "tenant_id", "status", "sort"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    key: Mapped[str] = mapped_column(String(64), nullable=False)
    name: Mapped[str] = mapped_column(String(128), default="")
    type: Mapped[str] = mapped_column(String(16), default="text")
    options: Mapped[list] = mapped_column(JSON, default=list)
    required: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str] = mapped_column(String(16), default="active", index=True)
    sort: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class CrmSavedView(Base):
    """Tenant-owned reusable CRM contact list view."""
    __tablename__ = "crm_saved_views"
    __table_args__ = (
        UniqueConstraint("tenant_id", "name", name="uq_crm_saved_views_tenant_name"),
        Index("ix_crm_saved_views_tenant_status", "tenant_id", "status"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    filters: Mapped[dict] = mapped_column(JSON, default=dict)
    columns: Mapped[list] = mapped_column(JSON, default=list)
    sort: Mapped[list] = mapped_column(JSON, default=list)
    status: Mapped[str] = mapped_column(String(16), default="active", index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class CrmInteraction(Base):
    """互动时间线：邮件 / 聊天 / 电话 / 订单 / 备注。"""
    __tablename__ = "crm_interactions"
    __table_args__ = (
        Index("ix_crm_interactions_tenant_contact", "tenant_id", "contact_id"),
        UniqueConstraint("tenant_id", "external_id", name="uq_crm_interactions_tenant_external_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    contact_id: Mapped[str] = mapped_column(String(36), index=True)
    channel: Mapped[str] = mapped_column(String(24), default="note")
    direction: Mapped[str] = mapped_column(String(16), default="out")
    summary: Mapped[str] = mapped_column(Text, default="")
    sentiment: Mapped[str] = mapped_column(String(16), default="")
    agent_drafted: Mapped[bool] = mapped_column(default=False)
    occurred_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
    source: Mapped[str] = mapped_column(String(32), default="")
    external_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    voided_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    correction_of_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)


class CrmTask(Base):
    """跟进待办 / 下一步最佳动作（Agent 可生成）。"""
    __tablename__ = "crm_tasks"
    __table_args__ = (
        Index("ix_crm_tasks_tenant_done", "tenant_id", "done"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    contact_id: Mapped[str] = mapped_column(String(36), index=True)
    task_type: Mapped[str] = mapped_column(String(32), default="follow_up")
    priority: Mapped[str] = mapped_column(String(16), default="normal")
    due_at: Mapped[datetime] = mapped_column(DateTime, nullable=True)
    done: Mapped[bool] = mapped_column(default=False, index=True)
    note: Mapped[str] = mapped_column(Text, default="")
    archived_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
