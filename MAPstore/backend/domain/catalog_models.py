from datetime import datetime

from sqlalchemy import (String, ForeignKey, JSON, Index, Integer, Boolean,
                        DateTime, UniqueConstraint, Text, BigInteger, Float,
                        LargeBinary, CheckConstraint)
from sqlalchemy.orm import Mapped, mapped_column

from MAPstore.core.db_base import Base, now, uid

class Product(Base):
    __tablename__ = "products"
    __table_args__ = (
        # (tenant_id, name)：覆盖等值/前缀查询与排序。
        # PG 搜索：0094 加 pg_trgm GIN + generated search_vector（不映射到 ORM，
        # SQLite 无此列；查询见 MAPstore.services.shop_catalog.search）
        Index("ix_products_tenant_name", "tenant_id", "name"),
        UniqueConstraint("tenant_id", "slug", name="uq_products_tenant_slug"),
        CheckConstraint(
            "hs_code IS NULL OR (length(hs_code) BETWEEN 6 AND 10)",
            name="ck_products_hs_code_length"),
        CheckConstraint(
            "country_of_origin IS NULL OR "
            "(length(country_of_origin) = 2 AND country_of_origin = upper(country_of_origin))",
            name="ck_products_country_of_origin_alpha2"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(255))
    # URL 标识；同一租户唯一。空/NULL 仅留给未回填的存量行（多 NULL 不冲突）
    slug: Mapped[str | None] = mapped_column(String(128), nullable=True, default=None)
    description: Mapped[str] = mapped_column(Text, default="")
    # 多语言文案：names/descriptions 存 {locale: 文案}，缺省回退 name/description
    names: Mapped[dict] = mapped_column(JSON, default=dict)
    descriptions: Mapped[dict] = mapped_column(JSON, default=dict)
    image_url: Mapped[str] = mapped_column(String(512), default="")
    price_cents: Mapped[int] = mapped_column(Integer, default=0)
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    stock: Mapped[int] = mapped_column(Integer, default=0)
    # stock is sellable inventory; reservations are tracked separately.
    reserved_stock: Mapped[int] = mapped_column(Integer, default=0)
    safety_stock: Mapped[int] = mapped_column(Integer, default=5)
    weight_g: Mapped[int] = mapped_column(Integer, default=0)
    # 外贸单据权威商品事实。NULL 表示商家尚未提供，绝不以默认值猜测。
    # HS 基础编码为 6 位，各国扩展最长 10 位；写边界仅接受 ASCII 数字。
    hs_code: Mapped[str | None] = mapped_column(String(10), nullable=True,
                                                 default=None)
    country_of_origin: Mapped[str | None] = mapped_column(
        String(2), nullable=True, default=None)
    # 规格维度名及顺序，如 ["Size", "Color"]；为空即无规格商品
    option_names: Mapped[list] = mapped_column(JSON, default=list)
    category_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    zone_id: Mapped[str | None] = mapped_column(String(36), nullable=True, index=True)
    active: Mapped[bool] = mapped_column(default=True)
    compliance_required: Mapped[bool] = mapped_column(default=False)
    battery: Mapped[bool] = mapped_column(default=False)
    certifications: Mapped[list] = mapped_column(JSON, default=list)
    # 收款渠道：stripe（实体商品）/ waffo（数字商品动态定价）。
    # t12_acceptance 仅限隔离非生产验收，由支付注册表再次 fail-closed。
    payment_provider: Mapped[str] = mapped_column(String(16), default="waffo")
    # Waffo 一次性商品 ID（PROD_xxx，仅 waffo 渠道需要）
    waffo_product_id: Mapped[str] = mapped_column(String(64), default="")
    # 划线价（原价）：> price_cents 时前台展示折扣并计入 on_sale 合集；0 表示不促销
    compare_at_price_cents: Mapped[int] = mapped_column(Integer, default=0)
    # 运营标签（如 ["kits", "new"]）：合集 /collections/{handle} 按标签取货
    tags: Mapped[list] = mapped_column(JSON, default=list)
    # 商品类型：simple（普通）/ bundle（捆绑，子件在 product_bundle_items）
    product_kind: Mapped[str] = mapped_column(String(16), default="simple")
    # Catalog-owned monotonic definition version for bundle quote snapshots.
    # The composition digest returned by the bundle read is still authoritative
    # for detecting out-of-band row changes; this counter makes intentional
    # bundle edits visible even when the resulting rows happen to normalize to
    # the same shape.
    bundle_version: Mapped[int] = mapped_column(Integer, default=1,
                                                 server_default="1")
    sale_policy: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
    sale_review: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
    preorder_reserved: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)
class ProductZonePrice(Base):
    """商品在某市场 zone 的本地标价（优先于汇率折算）。"""
    __tablename__ = "product_zone_prices"
    __table_args__ = (
        UniqueConstraint("product_id", "zone_id"),
        Index("ix_product_zone_prices_zone", "zone_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    zone_id: Mapped[str] = mapped_column(String(36), index=True)
    price_cents: Mapped[int] = mapped_column(Integer, default=0)
    currency: Mapped[str] = mapped_column(String(8), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)
class ShopCategory(Base):
    """商品分类：单层为主，parent_id 支持二级（够用且不至于让导航失控）。"""
    __tablename__ = "shop_categories"
    __table_args__ = (UniqueConstraint("tenant_id", "slug"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    slug: Mapped[str] = mapped_column(String(64))       # URL 友好标识
    name: Mapped[str] = mapped_column(String(128))
    # 多语言名称：names 存 {locale: 名}，缺省回退 name
    names: Mapped[dict] = mapped_column(JSON, default=dict)
    description: Mapped[str] = mapped_column(Text, default="")
    parent_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class PlatformCategoryMapping(Base):
    """An explicit platform taxonomy binding to one merchant-owned category."""
    __tablename__ = "platform_category_mappings"
    __table_args__ = (
        UniqueConstraint("merchant_tenant_id", "merchant_category_id",
                         name="uq_platform_category_mapping_merchant_category"),
        Index("ix_platform_category_mapping_lookup", "tenant_id",
              "platform_category_id", "merchant_tenant_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    # The platform tenant owns every mapping and is the only RLS writer.
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    platform_category_id: Mapped[str] = mapped_column(String(36), index=True)
    merchant_tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    merchant_category_id: Mapped[str] = mapped_column(String(36), index=True)
    created_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class ProductReview(Base):
    """商品评价：仅已妥投订单的买家可评，一个订单行一条。

    status: pending（待审核）/ published（已发布）/ rejected（已拒绝）。
    审核默认开启，避免刷评与不当内容直接上线。
    """
    __tablename__ = "product_reviews"
    __table_args__ = (UniqueConstraint("order_item_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    variant_sku: Mapped[str] = mapped_column(String(64), default="")
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    order_id: Mapped[str] = mapped_column(String(36), index=True)
    order_item_id: Mapped[str] = mapped_column(String(36))
    rating: Mapped[int] = mapped_column(Integer, default=5)   # 1-5
    title: Mapped[str] = mapped_column(String(128), default="")
    body: Mapped[str] = mapped_column(Text, default="")
    photos: Mapped[list] = mapped_column(JSON, default=list)  # 图评，最多 6 张 URL
    display_name: Mapped[str] = mapped_column(String(64), default="")
    status: Mapped[str] = mapped_column(String(16), default="pending",
                                        index=True)
    reply: Mapped[str] = mapped_column(Text, default="")      # 商家回复
    reviewed_by: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)
class ProductVariant(Base):
    """商品规格（SKU）：尺码 / 颜色等组合，库存与价格下沉到此层。

    商品可以没有任何 variant（无规格商品，库存与价格仍在 Product 上），
    一旦建了 variant，下单必须指定 variant_id，库存从 variant 扣减。
    price_cents / weight_g 为 0 表示继承商品主档，避免重复维护。
    """
    __tablename__ = "product_variants"
    __table_args__ = (UniqueConstraint("tenant_id", "sku"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(ForeignKey("products.id"),
                                            index=True)
    sku: Mapped[str] = mapped_column(String(64))
    barcode: Mapped[str] = mapped_column(String(64), default="", server_default="", nullable=False)
    # 规格组合，如 {"Size": "M", "Color": "Black"}
    options: Mapped[dict] = mapped_column(JSON, default=dict)
    price_cents: Mapped[int] = mapped_column(Integer, default=0)  # 0=随主档
    stock: Mapped[int] = mapped_column(Integer, default=0)
    reserved_stock: Mapped[int] = mapped_column(Integer, default=0)
    safety_stock: Mapped[int] = mapped_column(Integer, default=5)
    weight_g: Mapped[int] = mapped_column(Integer, default=0)     # 0=随主档
    image_url: Mapped[str] = mapped_column(String(512), default="")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)


class StockAdjustmentIdempotency(Base):
    """Durable receipt for a Catalog stock adjustment.

    The receipt is committed in the same transaction as the stock mutation.
    This makes a retry after a failed commit eligible to run again, while a
    committed receipt prevents a network retry from applying the mutation a
    second time.  The request hash rejects reuse of a key for different stock
    operations.
    """
    __tablename__ = "stock_adjustment_idempotencies"
    __table_args__ = (
        UniqueConstraint("tenant_id", "idempotency_key",
                         name="uq_stock_adjustment_idempotency_tenant_key"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    idempotency_key: Mapped[str] = mapped_column(String(128))
    request_hash: Mapped[str] = mapped_column(String(64))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)


class PurchaseOrder(Base):
    """采购单（PO）：供应商补货 → 到仓后校准库存。

    状态：draft → ordered → partial / received；draft|ordered → cancelled。
    """
    __tablename__ = "purchase_orders"
    __table_args__ = (
        Index("ix_purchase_orders_status", "status"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)  # 平台租户
    po_no: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    supplier: Mapped[str] = mapped_column(String(255), default="")
    status: Mapped[str] = mapped_column(String(16), default="draft")
    expected_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    received_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    note: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)
class PurchaseOrderLine(Base):
    """采购单行：挂商品或具体 SKU（variant）。"""
    __tablename__ = "purchase_order_lines"
    __table_args__ = (
        Index("ix_purchase_order_lines_po", "po_id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    po_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    variant_id: Mapped[str] = mapped_column(String(36), default="")
    qty: Mapped[int] = mapped_column(Integer, default=0)
    received_qty: Mapped[int] = mapped_column(Integer, default=0)
    unit_cost_cents: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
class OpsAutomationRun(Base):
    """商城运营自动化执行记录（低库存巡检 / 补货预警 / 汇率调价）。

    与 AI Agent 的 Run 分开：不依赖 Session，专门给 overview / 运营审计用。
    """
    __tablename__ = "ops_automation_runs"
    __table_args__ = (
        Index("ix_ops_automation_runs_kind_created", "kind", "created_at"),
        Index("ix_ops_automation_runs_status", "status"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    kind: Mapped[str] = mapped_column(String(32))  # low_stock_patrol | fx_reprice
    status: Mapped[str] = mapped_column(String(16), default="running")
    actions: Mapped[list] = mapped_column(JSON, default=list)
    error: Mapped[str] = mapped_column(Text, default="")
    started_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
class FxRate(Base):
    """兑美元汇率：1 外币 = rate_to_usd 美元（用于自动调价建议/折算）。

    这是**当前值**，更新即覆盖。旧值不销毁——写进 :class:`FxRateHistory`
    留档（B5-2），否则对账时无法回答「那天到底按什么汇率算的」。
    """
    __tablename__ = "fx_rates"
    currency: Mapped[str] = mapped_column(String(8), primary_key=True)
    rate_to_usd: Mapped[float] = mapped_column(Float, default=1.0)
    source: Mapped[str] = mapped_column(String(32), default="static")
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)
class FxRateHistory(Base):
    """汇率生效期历史（B5-2）：每次改汇率留一段，旧值可回溯。

    ``effective_to`` 为空表示当前生效段。查某一时刻的汇率 =
    ``effective_from <= t AND (effective_to IS NULL OR t < effective_to)``。

    为什么必须留档：``fx_rates`` 更新即覆盖，而订单的资金结论（结算折算、
    对账差异）是事后才复核的。旧值一销毁，「这笔订单当时按什么汇率入的账」
    就永远回答不了——只能拿今天的汇率去解释昨天的账，差额无处可归。
    订单侧另有 ``Order.fx_rate_to_usd`` 快照（B5-1），两者互为印证。
    """
    __tablename__ = "fx_rate_history"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    currency: Mapped[str] = mapped_column(String(8), index=True)
    rate_to_usd: Mapped[float] = mapped_column(Float, default=1.0)
    source: Mapped[str] = mapped_column(String(32), default="static")
    effective_from: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                     index=True)
    # 空 = 当前生效段
    effective_to: Mapped[datetime | None] = mapped_column(DateTime,
                                                          nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
class ShopImage(Base):
    """商品图片（存 DB：api 容器无持久卷，重建不丢图）。"""
    __tablename__ = "shop_images"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    mime: Mapped[str] = mapped_column(String(64), default="image/png")
    size: Mapped[int] = mapped_column(Integer, default=0)
    data: Mapped[bytes] = mapped_column(LargeBinary, default=b"")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
class ShopBlogPost(Base):
    """品牌志 / 博客文章：前台 /journal 列表与详情的数据源。

    正文存 Markdown 原文而非渲染后的 HTML —— 渲染策略（前台组件、
    SSR、llms.txt 纯文本）各不相同，存原文才能各取所需。
    """
    __tablename__ = "shop_blog_posts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "slug"),
        Index("ix_shop_blog_posts_tenant_pub", "tenant_id", "published_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    slug: Mapped[str] = mapped_column(String(128))
    title: Mapped[str] = mapped_column(String(255))
    excerpt: Mapped[str] = mapped_column(Text, default="")
    body: Mapped[str] = mapped_column(Text, default="")
    cover_url: Mapped[str] = mapped_column(String(512), default="")
    author: Mapped[str] = mapped_column(String(64), default="")
    tag: Mapped[str] = mapped_column(String(64), default="", index=True)
    # 多语言标题/摘要/正文（与 Product.names 同套路，缺失回落主字段）
    titles: Mapped[dict] = mapped_column(JSON, default=dict)
    excerpts: Mapped[dict] = mapped_column(JSON, default=dict)
    bodies: Mapped[dict] = mapped_column(JSON, default=dict)
    status: Mapped[str] = mapped_column(String(16), default="draft",
                                        index=True)  # draft/published
    published_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                          nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)
class ShopNewsletterSubscriber(Base):
    """邮件订阅名单。

    退订不删行而是置 status=unsubscribed：删掉之后同一邮箱再次订阅会
    重新进入发送池，等于把用户明确表达过的拒绝抹掉。
    """
    __tablename__ = "shop_newsletter_subscribers"
    __table_args__ = (UniqueConstraint("tenant_id", "email"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    email: Mapped[str] = mapped_column(String(255))
    lang: Mapped[str] = mapped_column(String(16), default="")
    source: Mapped[str] = mapped_column(String(32), default="shopfront")
    status: Mapped[str] = mapped_column(String(16), default="subscribed",
                                        index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)
class ShopReferral(Base):
    """推荐有礼：邀请人邮箱 + 被邀请人邮箱 + 邀请码。

    邀请码按 (tenant, 邀请人) 稳定复用，同一个人反复邀请拿到同一个码，
    否则分享出去的旧码会失效。
    """
    __tablename__ = "shop_referrals"
    __table_args__ = (
        Index("ix_shop_referrals_tenant_email", "tenant_id", "email"),
        UniqueConstraint("tenant_id", "email", "friend_email"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    email: Mapped[str] = mapped_column(String(255))
    friend_email: Mapped[str] = mapped_column(String(255))
    code: Mapped[str] = mapped_column(String(32), index=True)
    status: Mapped[str] = mapped_column(String(16), default="invited",
                                        index=True)  # invited/registered/rewarded
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)
class ShopWishlistItem(Base):
    """心愿单：登录用户的服务端收藏（未登录仍走前端 localStorage）。"""
    __tablename__ = "shop_wishlist_items"
    __table_args__ = (UniqueConstraint("tenant_id", "user_id", "product_id"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ShopSavedSearch(Base):
    """登录买家的服务端保存搜索；匿名保存仍由 Shopfront localStorage 承担。"""
    __tablename__ = "shop_saved_searches"
    __table_args__ = (
        UniqueConstraint("tenant_id", "user_id", "search_key",
                         name="uq_shop_saved_search_user_key"),
        Index("ix_shop_saved_search_user_updated", "tenant_id", "user_id",
              "updated_at", "id"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    query: Mapped[str] = mapped_column(String(300), default="")
    search: Mapped[str] = mapped_column(Text, default="")
    search_key: Mapped[str] = mapped_column(String(512), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now, index=True)
class PlatformContent(Base):
    """平台前台内容实体：banner（首页轮播）/ announcement（顶部公告）/
    cms_page（落地页）。titles/bodies 为 {locale: 文案} 多语言。"""
    __tablename__ = "platform_contents"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    content_type: Mapped[str] = mapped_column(String(24), index=True)
    handle: Mapped[str] = mapped_column(String(128), default="")
    titles: Mapped[dict] = mapped_column(JSON, default=dict)
    bodies: Mapped[dict] = mapped_column(JSON, default=dict)
    image_url: Mapped[str] = mapped_column(String(512), default="")
    link_url: Mapped[str] = mapped_column(String(512), default="")
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    active: Mapped[bool] = mapped_column(default=True)
    start_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    end_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)
class ShopSearchSynonym(Base):
    """站内搜索同义词（C1-4）。

    查询命中 ``term`` 或任一 alias（去首尾、大小写不敏感）时，展开为
    原文 + term + 全部 alias。按 ``tenant_id`` 隔离。
    """
    __tablename__ = "shop_search_synonyms"
    __table_args__ = (
        UniqueConstraint("tenant_id", "term",
                         name="uq_shop_search_synonyms_tenant_term"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    term: Mapped[str] = mapped_column(String(128))
    aliases: Mapped[list] = mapped_column(JSON, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class MarketplaceProduct(Base):
    """Platform-curated identity for one exact model/specification, not an offer."""
    __tablename__ = 'marketplace_products'
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    title: Mapped[str] = mapped_column(String(255))
    brand: Mapped[str] = mapped_column(String(128), default='')
    model: Mapped[str] = mapped_column(String(128), default='')
    specification: Mapped[str] = mapped_column(Text)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_by: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class MarketplaceOffer(Base):
    """Approved exact seller SKU association. Commercial facts stay in Product."""
    __tablename__ = 'marketplace_offers'
    __table_args__ = (
        UniqueConstraint('seller_tenant_id', 'product_id', 'variant_id',
                         name='uq_marketplace_offer_seller_sku'),
        CheckConstraint("condition IN ('new','used','refurbished')", name='ck_marketplace_offer_condition'),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)  # platform curator
    catalog_product_id: Mapped[str] = mapped_column(String(36), index=True)
    seller_tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    variant_id: Mapped[str] = mapped_column(String(36), default='')
    condition: Mapped[str] = mapped_column(String(16), default='new')
    identity_hash: Mapped[str] = mapped_column(String(64))
    # Immutable approval events retain the actual review snapshot.  The live
    # Product remains the commercial authority and is intentionally not copied.
    source_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    # Explicit, reviewable same-item evidence. Empty means a legacy approval
    # that must not be used by the new merge-governance flow.
    match_basis: Mapped[str] = mapped_column(String(24), default="")
    match_evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    reviewed_by: Mapped[str] = mapped_column(String(36))
    reviewed_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class MarketplaceOfferAudit(Base):
    """Append-only curator decisions for an exact seller SKU association."""
    __tablename__ = "marketplace_offer_audits"
    __table_args__ = (
        Index("ix_marketplace_offer_audits_offer_created", "offer_id", "created_at"),
        CheckConstraint(
            "action IN ('approved','reapproved','reassigned','revoked')",
            name="ck_marketplace_offer_audit_action",
        ),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    offer_id: Mapped[str] = mapped_column(String(36), index=True)
    action: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str] = mapped_column(Text, default="")
    catalog_product_id: Mapped[str] = mapped_column(String(36), index=True)
    previous_catalog_product_id: Mapped[str] = mapped_column(String(36), default="")
    seller_tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    variant_id: Mapped[str] = mapped_column(String(36), default="")
    condition: Mapped[str] = mapped_column(String(16))
    identity_hash: Mapped[str] = mapped_column(String(64))
    source_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    reviewed_by: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class MarketplaceIdentityLinkAudit(Base):
    """Dedicated immutable audit for evidence-backed merge/unmerge actions.

    Offer approval history remains the source of truth for approval decisions;
    this table records only the later canonical identity-link governance action.
    """
    __tablename__ = "marketplace_identity_link_audits"
    __table_args__ = (
        Index("ix_marketplace_identity_link_audits_offer_created", "offer_id", "created_at"),
        CheckConstraint("action IN ('merged','unmerged')",
                       name="ck_marketplace_identity_link_audit_action"),
        CheckConstraint("match_basis IN ('gtin','brand_mpn','platform_binding')",
                       name="ck_marketplace_identity_link_audit_basis"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    offer_id: Mapped[str] = mapped_column(String(36), index=True)
    action: Mapped[str] = mapped_column(String(16))
    reason: Mapped[str] = mapped_column(Text)
    match_basis: Mapped[str] = mapped_column(String(24))
    match_evidence: Mapped[dict] = mapped_column(JSON, default=dict)
    catalog_product_id: Mapped[str] = mapped_column(String(36), index=True)
    previous_catalog_product_id: Mapped[str] = mapped_column(String(36), default="")
    seller_tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    variant_id: Mapped[str] = mapped_column(String(36), default="")
    before_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    after_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    expected_version: Mapped[int] = mapped_column(Integer)
    resulting_version: Mapped[int] = mapped_column(Integer)
    reviewed_by: Mapped[str] = mapped_column(String(36))
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
