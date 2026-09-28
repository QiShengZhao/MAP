import hashlib
from datetime import datetime

from sqlalchemy import (String, ForeignKey, JSON, Index, Integer, Boolean,
                        DateTime, UniqueConstraint, Text, BigInteger, Float,
                        LargeBinary, CheckConstraint)
from sqlalchemy.orm import Mapped, mapped_column, validates

from MAPstore.core.db_base import Base, now, uid
from MAPstore.backend.domain.receipt_storage_guards import (
    PAYMENT_REFUND_RECEIPT_CHECKS,
)


def tracking_event_fingerprint(occurred_at, location, description) -> str:
    if isinstance(occurred_at, datetime):
        occurred_at = occurred_at.isoformat()
    parts = [str(occurred_at or "").strip(), str(location or "").strip(), str(description or "").strip()]
    return hashlib.sha256("\x1f".join(parts).encode("utf-8")).hexdigest()

class SellerLedgerEntry(Base):
    """商家结算台账：不可变流水，余额恒等于 SUM(amount_cents)。

    entry_type / 金额方向（分，卖家视角）：
    - sale              +商品净额（subtotal - discount；运费与税费归平台）
    - commission        -平台抽成（按下单时 commission_rate_bps 快照）
    - refund            -退款冲回的商品净额（按退款占比）
    - commission_refund +随退款返还的抽成
    - payout            -提现冻结/出账
    - payout_reversal   +提现被驳回退回

    幂等：(ref_id, entry_type) 唯一——订单重复回调/重复计提直接冲突丢弃。
    """
    __tablename__ = "seller_ledger_entries"
    __table_args__ = (
        UniqueConstraint("ref_id", "entry_type",
                         name="uq_seller_ledger_ref_type"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)  # 卖家租户
    entry_type: Mapped[str] = mapped_column(String(32), index=True)
    ref_id: Mapped[str] = mapped_column(String(36), index=True)     # 订单/提现 id
    order_no: Mapped[str] = mapped_column(String(32), default="")
    amount_cents: Mapped[int] = mapped_column(Integer, default=0)   # 正入负出
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    # 跨币种汇总用的快照（B5-3）。取自订单下单时锁定的汇率，**不是记账当刻的**
    # ——否则同一笔订单的入账与冲回会用两个汇率，差额永远抹不平。
    # 0 = 无快照（0087 之前的存量流水），汇总时据此拒绝跨币种相加。
    fx_rate_to_usd: Mapped[float] = mapped_column(Float, default=0.0)
    usd_amount_cents: Mapped[int] = mapped_column(Integer, default=0)
    commission_rate_bps: Mapped[int] = mapped_column(Integer, default=0)
    memo: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)
class SellerPayout(Base):
    """商家提现单：requested(申请) → paid(已打款) / rejected(驳回)。

    申请即在台账写 payout 负向流水冻结金额，驳回写 payout_reversal 退回，
    因此可提现余额 = SUM(台账) 恒成立，不会重复提现。
    """
    __tablename__ = "seller_payouts"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    amount_cents: Mapped[int] = mapped_column(Integer, default=0)
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    status: Mapped[str] = mapped_column(String(24), default="requested",
                                        index=True)
    method: Mapped[str] = mapped_column(String(32), default="bank")
    account_info: Mapped[str] = mapped_column(String(512), default="")
    seller_note: Mapped[str] = mapped_column(String(255), default="")
    admin_note: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)
    settled_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                        nullable=True)
    external_ref: Mapped[str] = mapped_column(String(128), default="")  # 支付机构交易号
class ShippingZone(Base):
    __tablename__ = "shipping_zones"
    __table_args__ = (
        CheckConstraint(
            "free_shipping_threshold_cents >= 0 AND free_shipping_max_weight_g >= 0",
            name="ck_shipping_zone_free_threshold_nonnegative"),
        CheckConstraint(
            "handling_business_days >= 0 AND transit_min_business_days >= 0 "
            "AND transit_max_business_days >= 0",
            name="ck_shipping_zone_sla_days_nonnegative"),
        CheckConstraint(
            "transit_min_business_days <= transit_max_business_days",
            name="ck_shipping_zone_transit_range"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(128))
    countries: Mapped[list] = mapped_column(JSON, default=list)  # ISO 二字码列表
    base_fee_cents: Mapped[int] = mapped_column(Integer, default=0)
    addl_item_fee_cents: Mapped[int] = mapped_column(Integer, default=0)
    # ``NULL`` means brokerage has not been quoted for this destination.  It
    # must not have a server/default of 0: a configured zero is a confirmed
    # buyer-facing fact, while an absent rule remains fail-closed.
    brokerage_fee_cents: Mapped[int | None] = mapped_column(Integer,
                                                              nullable=True)
    # 计重运费：首重克数内只收 base_fee，超出部分按每千克费率加收（0 = 不计重）
    per_kg_fee_cents: Mapped[int] = mapped_column(Integer, default=0)
    free_weight_g: Mapped[int] = mapped_column(Integer, default=0)
    # 0 means the rule is disabled.  These values are buyer-facing business
    # days and are deliberately stored on the zone so quotes and orders use
    # one auditable SLA configuration.
    free_shipping_threshold_cents: Mapped[int] = mapped_column(Integer, default=0)
    free_shipping_max_weight_g: Mapped[int] = mapped_column(Integer, default=0)
    handling_business_days: Mapped[int] = mapped_column(Integer, default=0)
    transit_min_business_days: Mapped[int] = mapped_column(Integer, default=0)
    transit_max_business_days: Mapped[int] = mapped_column(Integer, default=0)
    # 市场币种 + 发货仓：同一商品可按 zone 展示本地价
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    warehouse: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)

    def __init__(self, **kwargs):
        super().__init__(**kwargs)
        # SQLAlchemy column defaults are normally applied at INSERT time.
        # Admin validation and quote/unit paths can inspect a newly-created
        # zone before flush, so keep the production-safe zero defaults true in
        # memory as well as in the database.
        for field in (
                "free_shipping_threshold_cents", "free_shipping_max_weight_g",
                "handling_business_days", "transit_min_business_days",
                "transit_max_business_days"):
            if getattr(self, field, None) is None:
                setattr(self, field, 0)
        minimum = int(self.transit_min_business_days or 0)
        maximum = int(self.transit_max_business_days or 0)
        if minimum > maximum:
            raise ValueError("transit_min_business_days cannot exceed transit_max_business_days")

    @property
    def processing_business_days(self) -> int:
        """Compatibility name for integrations that call handling processing."""
        return int(self.handling_business_days or 0)

    @processing_business_days.setter
    def processing_business_days(self, value: int) -> None:
        self.handling_business_days = value

    @validates("brokerage_fee_cents", "free_shipping_threshold_cents", "free_shipping_max_weight_g",
               "handling_business_days",
               "transit_min_business_days", "transit_max_business_days")
    def _validate_sla_integer(self, key: str, value: object) -> int | None:
        if key == "brokerage_fee_cents" and value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, int) or value < 0:
            raise ValueError(f"{key} must be a non-negative integer")
        if key == "transit_max_business_days" and value < int(self.transit_min_business_days or 0):
            raise ValueError("transit_max_business_days cannot be less than transit_min_business_days")
        return value
class Order(Base):
    __tablename__ = "orders"
    __table_args__ = (
        # A checkout attempt is a financial write.  The browser can retry a
        # timed-out request, and payment-session creation must never turn that
        # retry into a second order / inventory reservation.
        UniqueConstraint("checkout_idempotency_key",
                         name="uq_orders_checkout_idempotency_key"),
        # One approved quote can materialize at most one Order.  Non-B2B
        # orders keep b2b_quote_id NULL, so they do not collide here.
        Index("uq_orders_b2b_quote", "seller_tenant_id", "b2b_quote_id",
              unique=True),
        # A subscription period may materialize at most one invoice Order.
        Index("uq_orders_subscription_period", "seller_tenant_id",
              "subscription_id", "subscription_billing_period", unique=True),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)  # 买家租户
    # 批次 D · 拆单/合单/补发：子单指向父单；original=普通订单。
    parent_order_id: Mapped[str] = mapped_column(String(36), default="",
                                                  index=True)
    order_kind: Mapped[str] = mapped_column(String(16), default="original")
    # original / split / merged / reshipment
    change_reason: Mapped[str] = mapped_column(Text, default="")
    # 卖家租户（多商家：单店结算，一单只属一个店铺；历史订单=平台自营）
    seller_tenant_id: Mapped[str] = mapped_column(String(36), default="",
                                                  index=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    order_no: Mapped[str] = mapped_column(String(32), unique=True)   # SHOP- 前缀
    status: Mapped[str] = mapped_column(String(32), default="pending_payment", index=True)
    is_test: Mapped[bool] = mapped_column(Boolean, default=False, nullable=False, index=True)
    currency: Mapped[str] = mapped_column(String(8), default="USD")
    subtotal_cents: Mapped[int] = mapped_column(Integer, default=0)
    shipping_fee_cents: Mapped[int] = mapped_column(Integer, default=0)
    # A configured zero is a confirmed brokerage fact; legacy orders keep the
    # durable integer fallback while the quote snapshot preserves the public
    # status/source distinction.
    brokerage_fee_cents: Mapped[int] = mapped_column(Integer, default=0)
    total_cents: Mapped[int] = mapped_column(Integer, default=0)
    # The public quote is the immutable money boundary for a checkout.  Keep
    # both its identity and the exact server facts used to create the Order.
    quote_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    quote_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    address: Mapped[dict] = mapped_column(JSON, default=dict)        # 收货地址快照
    # 访客下单：无账号时 user_id 为空，靠邮箱 + 查询令牌访问订单
    guest_email: Mapped[str] = mapped_column(String(255), default="",
                                             index=True)
    # 查询令牌的 SHA-256（明文只在下单响应里返回一次，不落库）
    guest_token_hash: Mapped[str] = mapped_column(String(64), default="",
                                                  index=True)
    # Checkout request replay.  The key is supplied by the browser and the
    # fingerprint rejects accidental reuse with a different basket.
    checkout_idempotency_key: Mapped[str | None] = mapped_column(String(128),
                                                                   nullable=True)
    checkout_request_hash: Mapped[str] = mapped_column(String(64), default="")
    # B2B approved-quote handoff snapshot.  Order owns the durable copy; the
    # ERP quote remains the source of the request but never writes this DB.
    b2b_quote_id: Mapped[str | None] = mapped_column(String(36),
                                                      nullable=True, index=True)
    b2b_contact_id: Mapped[str] = mapped_column(String(36), default="",
                                                index=True)
    b2b_quote_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    b2b_contact_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)
    b2b_handoff_request_hash: Mapped[str] = mapped_column(String(64),
                                                          default="")
    subscription_id: Mapped[str | None] = mapped_column(String(36),
                                                         nullable=True,
                                                         index=True)
    subscription_billing_period: Mapped[str | None] = mapped_column(
        String(64), nullable=True, index=True)
    subscription_invoice_request_hash: Mapped[str] = mapped_column(
        String(64), default="")
    # Storefront attribution session captured with the checkout intent.  It is
    # later resolved by the server-side payment callback, never trusted as a
    # client-reported conversion event.
    marketing_session_id: Mapped[str] = mapped_column(String(64), default="",
                                                       index=True)
    # Server-verified editorial source captured only while the buyer's
    # consent receipt is granted.  The browser never supplies this value.
    marketing_content_source_id: Mapped[str] = mapped_column(String(128), default="",
                                                               index=True)
    # The original hosted-checkout URL is part of the replay response.  Without
    # persisting it, a network retry would create another payment session.
    checkout_url: Mapped[str] = mapped_column(String(2048), default="")
    checkout_expires_at: Mapped[str] = mapped_column(String(64), default="")
    waffo_session_id: Mapped[str] = mapped_column(String(64), default="")
    # 支付单号（Stripe 存 pi_*）：webhook 退款/争议按此反查，需索引
    waffo_order_id: Mapped[str] = mapped_column(String(64), default="",
                                                index=True)
    stripe_session_id: Mapped[str] = mapped_column(String(128), default="")
    # B6-2：通道无关的收单标识。此前只有上面三个通道专有列，退款只能靠
    # pi_ 前缀猜通道；接第二家收单后靠猜必然猜错。空值 = 存量旧单，
    # 退款侧按 pi_ 前缀兜底推断（见 _execute_order_refund）。
    payment_provider: Mapped[str] = mapped_column(String(16), default="")
    payment_ref: Mapped[str] = mapped_column(String(128), default="",
                                             index=True)
    discount_cents: Mapped[int] = mapped_column(Integer, default=0)
    coupon_code: Mapped[str] = mapped_column(String(64), default="")
    # 已退金额（分）：支持多次部分退款累计，等于 total_cents 即全额退完
    refunded_cents: Mapped[int] = mapped_column(Integer, default=0)
    # 已退金额里应冲减的销项税（分，累计）。退给买家的税要能在申报时冲掉，
    # 否则平台按原始销项缴、退出去的税就成了净损失（B-TAX1 §4 差距 3）。
    # 存量订单不回填：这里的 0 是「无记录」，refund_tax_ledger.py 据此排除。
    refunded_tax_cents: Mapped[int] = mapped_column(Integer, default=0)
    # 税费快照：DDP 时已计入 total_cents；DDU 时仅记录预估，买家收货另付
    tax_cents: Mapped[int] = mapped_column(Integer, default=0)
    duty_cents: Mapped[int] = mapped_column(Integer, default=0)
    tax_rate_bps: Mapped[int] = mapped_column(Integer, default=0)
    incoterm: Mapped[str] = mapped_column(String(8), default="DDP")
    # 汇率快照（B5-1）：下单当刻锁定，此后 FxRate 怎么改都不影响这笔订单。
    # base_amount_usd_cents 是**整数分**——折算完立即取整落库，不让浮点继续
    # 在资金链路里传递（FxRate.rate_to_usd 是 Float，累加会攒出误差）。
    fx_rate_to_usd: Mapped[float] = mapped_column(Float, default=1.0)
    base_amount_usd_cents: Mapped[int] = mapped_column(Integer, default=0)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # 列表页排序 / 仪表盘趋势窗口过滤走此索引
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)
class OrderItem(Base):
    __tablename__ = "order_items"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), index=True)
    product_id: Mapped[str] = mapped_column(String(36), index=True)
    product_name: Mapped[str] = mapped_column(String(255), default="")  # 快照
    unit_price_cents: Mapped[int] = mapped_column(Integer, default=0)   # 快照
    qty: Mapped[int] = mapped_column(Integer, default=1)
    # 批次 D · 拆单/改品/补发：原始订购量与原始订单行，审计可回追。
    original_qty: Mapped[int | None] = mapped_column(Integer, nullable=True)
    original_item_id: Mapped[str] = mapped_column(String(36), default="")
    # 批次 D · D1 拆单：原行已拆出数量（qty 保持原始订购量不变，用于资损回追）。
    allocated_qty: Mapped[int] = mapped_column(Integer, default=0)
    # 规格快照：variant 可能被改名或下架，订单必须留存下单时的样子
    variant_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    variant_sku: Mapped[str] = mapped_column(String(64), default="")
    variant_label: Mapped[str] = mapped_column(String(255), default="")
    # ---- 行级履约/退款计数（二期批次 B · B1-3）----
    # 订单状态将由这几列**派生**（B1-4）：全发=shipped，部分发=partially_shipped。
    # 都默认 0；存量数据由迁移 0083 一次性回填，不留给运行时猜。
    shipped_qty: Mapped[int] = mapped_column(Integer, default=0)
    refunded_qty: Mapped[int] = mapped_column(Integer, default=0)
    returned_qty: Mapped[int] = mapped_column(Integer, default=0)
    cancelled_qty: Mapped[int] = mapped_column(Integer, default=0)
    # ---- 行级金额分摊（B3-1 开始写入）----
    # 目前只有订单级 discount_cents / tax_cents 落库，行级分摊是下单时的内存
    # 临时计算（_stripe_items_with_discount），算完即弃。退款要按行推导金额就
    # 必须有这两列；先建列，B3-1 再让下单流程写进来。
    discount_cents: Mapped[int] = mapped_column(Integer, default=0)
    tax_cents: Mapped[int] = mapped_column(Integer, default=0)
    # C4 bundle composition snapshot: child product ids and per-parent qty.
    bundle_components: Mapped[list] = mapped_column(JSON, default=list)
    sale_snapshot: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
    customization: Mapped[dict] = mapped_column(JSON, default=dict, server_default="{}")
class OrderOperation(Base):
    """批次 D · 订单操作审计：拆单/合单/改址/改品/补发。"""
    __tablename__ = "order_operations"
    __table_args__ = (
        Index("ix_order_operations_order_created", "order_id", "created_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    order_id: Mapped[str] = mapped_column(String(36), index=True)
    order_item_id: Mapped[str] = mapped_column(String(36), default="")
    operation: Mapped[str] = mapped_column(String(24), index=True)
    # split / merge / address_change / item_replace / reshipment
    before_json: Mapped[dict] = mapped_column(JSON, default=dict)
    after_json: Mapped[dict] = mapped_column(JSON, default=dict)
    reason: Mapped[str] = mapped_column(Text, default="")
    actor_id: Mapped[str] = mapped_column(String(36), default="")
    actor_kind: Mapped[str] = mapped_column(String(16), default="user")
    # user / agent
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)
class Shipment(Base):
    __tablename__ = "shipments"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    # 二期批次 B · B2-1：唯一约束改普通索引。一单一运单是**结构性**阻塞——
    # 部分发货不是「没实现」而是 DB 层锁死，ship_batch 遇到已有 shipment 时是
    # 覆写 carrier/tracking（把上一个包裹的运单号抹掉），不是新建第二条。
    # 去掉唯一约束后，「这单发过货没有」不能再用「有没有 Shipment」判断，
    # 要看 OrderItem.shipped_qty；读取侧也不能再假定 scalar() 只有一条。
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), index=True)
    # 批次 D · D2 分仓路由：本运单从哪个仓发出。
    warehouse_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    carrier: Mapped[str] = mapped_column(String(64), default="")
    tracking_no: Mapped[str] = mapped_column(String(128), default="", index=True)
    track17_num: Mapped[str] = mapped_column(String(64), default="")  # 17TRACK 注册号
    track17_registered: Mapped[bool] = mapped_column(default=False)
    status: Mapped[str] = mapped_column(String(32), default="shipped", index=True)
    shipped_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
class ShipmentItem(Base):
    """运单包含的订单行与数量（二期批次 B · B2-1）。

    一条 Shipment 对应一个包裹，ShipmentItem 说明这个包裹里装了哪几行、各几件。
    没有这张表，「部分发货」只能靠订单级状态猜，无法回答「哪几件已经在路上」。

    ``qty`` 与 ``OrderItem.shipped_qty`` 是**同一事实的两处记录**：前者是明细、
    后者是汇总。写入侧必须在同一事务里同时更新，否则会出现「运单里有 3 件、
    行上只记了 2 件」这类对不上的账。汇总列保留是因为绝大多数读取（列表页、
    状态派生）只要总数，每次去聚合明细表不划算。
    """

    __tablename__ = "shipment_items"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    shipment_id: Mapped[str] = mapped_column(ForeignKey("shipments.id"),
                                             index=True)
    order_item_id: Mapped[str] = mapped_column(ForeignKey("order_items.id"),
                                               index=True)
    # 批次 D · D2 分仓路由：该行商品从哪个仓发出。
    warehouse_id: Mapped[str | None] = mapped_column(
        String(36), nullable=True, default=None, server_default=None)
    qty: Mapped[int] = mapped_column(Integer, default=0)
class TrackingEvent(Base):
    __tablename__ = "tracking_events"
    __table_args__ = (
        Index("uq_tracking_events_event_fingerprint",
              "shipment_id", "event_fingerprint", unique=True),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    shipment_id: Mapped[str] = mapped_column(ForeignKey("shipments.id"), index=True)
    occurred_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    location: Mapped[str] = mapped_column(String(255), default="")
    description: Mapped[str] = mapped_column(Text, default="")
    event_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
class ShopFunnelEvent(Base):
    """商城转化漏斗埋点（与物流 tracking_events 无关）。

    前端关键节点（商品详情/加购/结算/支付跳转）上报；overview 聚合计数。
    """
    __tablename__ = "shop_funnel_events"
    # 每个查询都先按 env 过滤（sim 与 prod 绝不混算），所以 env 必须在复合索引
    # 里而不只是普通列——否则 sim 数据量起来后 prod 的漏斗聚合会被一起扫。
    __table_args__ = (Index("ix_shop_funnel_tenant_env_created",
                            "tenant_id", "env", "created_at"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    event: Mapped[str] = mapped_column(String(32), index=True)
    session_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    product_id: Mapped[str] = mapped_column(String(36), default="")
    order_id: Mapped[str] = mapped_column(String(36), default="")
    path: Mapped[str] = mapped_column(String(255), default="")
    meta: Mapped[dict] = mapped_column(JSON, default=dict)
    # 二期批次 A · N1：归因字段扩展，agent 的 Signals 契约靠这些字段感知获客渠道
    # 与实验分组（docs/phase2/plan.md §5.0/§5.1）。全部有默认值，旧数据不受影响。
    env: Mapped[str] = mapped_column(String(8), default="prod")
    utm_source: Mapped[str] = mapped_column(String(128), default="")
    utm_medium: Mapped[str] = mapped_column(String(128), default="")
    utm_campaign: Mapped[str] = mapped_column(String(128), default="")
    referrer: Mapped[str] = mapped_column(String(512), default="")
    device: Mapped[str] = mapped_column(String(16), default="")
    country: Mapped[str] = mapped_column(String(2), default="")
    placement: Mapped[str] = mapped_column(String(64), default="")
    variant_id: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
class ShopSession(Base):
    """访客会话（漏斗事件的会话级归因聚合）。

    与 ``ShopFunnelEvent.session_id`` 同一空间；每个 session 落一行。
    首末次触点**分开存**（``first_*``/``last_*``）——两者归因结论常相反
    （docs/phase2/batch0-plan.md §1.2），只存一个会在事后丢掉另一半事实，
    且流量已经发生过，丢了就是永久丢失，不能靠以后回填。
    """
    __tablename__ = "shop_sessions"
    __table_args__ = (UniqueConstraint("tenant_id", "session_id",
                                       name="uq_shop_sessions_tenant_session"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    session_id: Mapped[str] = mapped_column(String(64), index=True)
    env: Mapped[str] = mapped_column(String(8), default="prod")
    first_utm_source: Mapped[str] = mapped_column(String(64), default="")
    first_utm_medium: Mapped[str] = mapped_column(String(64), default="")
    first_utm_campaign: Mapped[str] = mapped_column(String(128), default="")
    last_utm_source: Mapped[str] = mapped_column(String(64), default="")
    last_utm_medium: Mapped[str] = mapped_column(String(64), default="")
    last_utm_campaign: Mapped[str] = mapped_column(String(128), default="")
    landing_path: Mapped[str] = mapped_column(String(255), default="")
    referrer: Mapped[str] = mapped_column(String(512), default="")
    device: Mapped[str] = mapped_column(String(16), default="")
    country: Mapped[str] = mapped_column(String(2), default="")
    locale: Mapped[str] = mapped_column(String(16), default="")
    # 登录后回填，打通匿名→登录的归因链路
    user_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    converted_order_id: Mapped[str] = mapped_column(String(36), default="")
    started_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                    onupdate=now)


class ShopAnalyticsConsentReceipt(Base):
    """Order authority for optional anonymous storefront analytics.

    Only a SHA-256 digest of a random browser credential is retained. The
    receipt intentionally has no email, IP, user-agent, or buyer identity.
    """
    __tablename__ = "shop_analytics_consent_receipts"
    __table_args__ = (
        UniqueConstraint("token_hash", name="uq_shop_analytics_consent_token_hash"),
        Index("ix_shop_analytics_consent_status_updated", "status", "updated_at"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    token_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(16), default="denied", index=True)
    policy_version: Mapped[str] = mapped_column(String(32),
                                                 default="shop-analytics-v1")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                  onupdate=now)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)


class AnalyticsEvent(Base):
    """统一埋点事件：商城买家(source=shopfront) + ERP 商家(source=erp)。

    供 ERP 数据分析看板聚合；旧 shop_funnel_events 仅保留转化漏斗兼容。
    """
    __tablename__ = "analytics_events"
    __table_args__ = (
        Index("ix_analytics_events_source_event_created",
              "source", "event", "created_at"),
        Index("ix_analytics_events_tenant_created",
              "tenant_id", "created_at"),
        # Buyer events are stored under the platform tenant for RLS. Seller
        # funnel reads need attribution plus receive-time predicates together.
        Index("ix_analytics_events_seller_funnel_window",
              "seller_tenant_id", "env", "source", "event", "consent",
              "occurred_at"),
        UniqueConstraint("tenant_id", "idempotency_key",
                         name="uq_analytics_events_tenant_idempotency"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True, default="")
    # Nullable preserves pre-0198 platform-scoped events. Order fills this
    # only after Catalog and Platform authority checks at write time.
    seller_tenant_id: Mapped[str | None] = mapped_column(String(36), nullable=True,
                                                         index=True)
    source: Mapped[str] = mapped_column(String(16), index=True)
    event: Mapped[str] = mapped_column(String(32), index=True)
    actor: Mapped[str] = mapped_column(String(128), default="")
    session_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    path: Mapped[str] = mapped_column(String(255), default="")
    meta: Mapped[dict] = mapped_column(JSON, default=dict)
    # 4F CommerceSignal envelope.  Nullable idempotency preserves legacy
    # callers while keyed signals are exactly-once within a tenant.
    env: Mapped[str] = mapped_column(String(8), default="prod", index=True)
    actor_scope: Mapped[str] = mapped_column(String(24), default="anonymous")
    locale: Mapped[str] = mapped_column(String(16), default="")
    context: Mapped[dict] = mapped_column(JSON, default=dict)
    occurred_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                   index=True)
    consent: Mapped[str] = mapped_column(String(24), default="unknown")
    source_version: Mapped[str] = mapped_column(String(32),
                                                 default="legacy:v1")
    schema_version: Mapped[int] = mapped_column(Integer, default=1)
    event_version: Mapped[int] = mapped_column(Integer, default=1)
    idempotency_key: Mapped[str | None] = mapped_column(String(128),
                                                         nullable=True)
    signal_fingerprint: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now, index=True)
class ShopSearchQuery(Base):
    """站内搜索词（需求信号，不是行为日志）。

    与 ``analytics_events.meta.query`` 职责不同：那边是看板用的 JSON 埋点，
    这边是给选品 agent 用的「用户搜了什么、命中几条、点了哪件」。query 必须
    是独立列——零结果（``results_count=0``）要能按词扫，埋在 JSON 里扫不起。

    ``results_count=-1`` 表示未知（上报时结果还没回来），**不要用 0 表示未知**，
    0 是「搜了但目录没有」，那正是最值钱的信号（docs/phase2/batchC-plan.md §2）。
    """
    __tablename__ = "shop_search_queries"
    __table_args__ = (
        Index("ix_shop_search_queries_tenant_env_created",
              "tenant_id", "env", "created_at"),
        Index("ix_shop_search_queries_tenant_norm",
              "tenant_id", "query_norm"),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    env: Mapped[str] = mapped_column(String(8), default="prod")
    session_id: Mapped[str] = mapped_column(String(64), default="", index=True)
    query: Mapped[str] = mapped_column(String(128), default="")
    query_norm: Mapped[str] = mapped_column(String(128), default="")
    results_count: Mapped[int] = mapped_column(Integer, default=-1)
    clicked_product_id: Mapped[str] = mapped_column(String(36), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)
class ShopCoupon(Base):
    __tablename__ = "shop_coupons"
    __table_args__ = (UniqueConstraint("tenant_id", "code",
                                       name="uq_shop_coupons_tenant_code"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True, default="")
    code: Mapped[str] = mapped_column(String(64), index=True)
    # percent: value 为 1-100 的折扣百分比；fixed: value 为固定减额（分）
    kind: Mapped[str] = mapped_column(String(16), default="percent")
    value: Mapped[int] = mapped_column(Integer, default=0)
    min_subtotal_cents: Mapped[int] = mapped_column(Integer, default=0)
    max_uses: Mapped[int] = mapped_column(Integer, default=0)  # 0 = 不限次
    used_count: Mapped[int] = mapped_column(Integer, default=0)
    expires_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
class BuyerAddress(Base):
    """买家地址簿（结算时可选用，下单时仍写订单地址快照）。"""
    __tablename__ = "buyer_addresses"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(128), default="")
    phone: Mapped[str] = mapped_column(String(32), default="")
    country: Mapped[str] = mapped_column(String(8), default="")
    state: Mapped[str] = mapped_column(String(64), default="")
    city: Mapped[str] = mapped_column(String(64), default="")
    line1: Mapped[str] = mapped_column(String(255), default="")
    line2: Mapped[str] = mapped_column(String(255), default="")
    zip: Mapped[str] = mapped_column(String(16), default="")
    is_default: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)
class RefundRequest(Base):
    """买家售后退款申请：管理端审批后走 Stripe 退款。"""
    __tablename__ = "refund_requests"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    user_id: Mapped[str] = mapped_column(String(36), index=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), index=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    # 申请退款金额（分）；0 表示全额，审批时按订单总额处理
    amount_cents: Mapped[int] = mapped_column(Integer, default=0)
    status: Mapped[str] = mapped_column(String(32), default="pending", index=True)
    reviewed_by: Mapped[str] = mapped_column(String(36), default="")
    reviewed_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    # Order-owned immutable decision facts.  Legacy rows may be blank; every
    # new internal decision is validated before these fields are written.
    decision_reason: Mapped[str] = mapped_column(String(1000), default="")
    decision_operation_key: Mapped[str] = mapped_column(String(128), default="")
    refund_id: Mapped[str] = mapped_column(String(64), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class PaymentRefundReceipt(Base):
    """Immutable, ORDER-owned evidence for a settled provider refund.

    This is deliberately not a provider payload archive.  It records only the
    identifiers and money facts that were checked against the authoritative
    order before local refund counters, settlement, and state are advanced.
    The two uniqueness guards make a provider refund id or a stable provider
    idempotency key usable exactly once for one Order-owned money movement.
    """
    __tablename__ = "payment_refund_receipts"
    __table_args__ = (
        UniqueConstraint("provider", "provider_refund_id",
                         name="uq_payment_refund_receipts_provider_refund"),
        UniqueConstraint("provider", "idempotency_key",
                         name="uq_payment_refund_receipts_provider_key"),
        UniqueConstraint("order_id", "cumulative_refunded_cents",
                         name="uq_payment_refund_receipts_order_position"),
        Index("ix_payment_refund_receipts_order_id", "order_id"),
        Index("ix_payment_refund_receipts_payment_ref", "payment_ref"),
        Index("ix_payment_refund_receipts_verified_at",
              "provider_verified_at"),
        CheckConstraint("amount_cents > 0",
                        name="ck_payment_refund_receipts_amount_positive"),
        CheckConstraint("cumulative_refunded_cents >= amount_cents",
                        name="ck_payment_refund_receipts_cumulative_valid"),
        *(CheckConstraint(expression, name=name)
          for name, expression in PAYMENT_REFUND_RECEIPT_CHECKS),
    )
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    provider: Mapped[str] = mapped_column(String(32))
    # Provider-generated `re_...`-style ID.  The raw provider response is
    # intentionally never persisted here.
    provider_refund_id: Mapped[str] = mapped_column(String(128))
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"))
    order_no: Mapped[str] = mapped_column(String(64), default="")
    payment_ref: Mapped[str] = mapped_column(String(128))
    amount_cents: Mapped[int] = mapped_column(Integer)
    # The post-refund Order counter.  It is both an audit fact and an
    # additional guard against two provider operations claiming one position.
    cumulative_refunded_cents: Mapped[int] = mapped_column(Integer)
    currency: Mapped[str] = mapped_column(String(8))
    # Deterministic key sent to the provider.  Persisting it makes a retry
    # auditable without retaining a request body or buyer data.
    idempotency_key: Mapped[str] = mapped_column(String(128))
    # Receipts are inserted only after the provider has confirmed this state.
    status: Mapped[str] = mapped_column(String(32), default="succeeded")
    # ``order_execution`` means this service initiated and verified the
    # provider refund.  ``provider_webhook`` is a verified external Stripe
    # refund first observed through its signed delivery.
    source: Mapped[str] = mapped_column(String(32), default="order_execution")
    provider_verified_at: Mapped[datetime] = mapped_column(DateTime,
                                                            default=now)
    # A delivery receipt remains separate in processed_webhook_events.  These
    # optional references only link that proof to this transaction evidence.
    # PostgreSQL permits exactly one blank -> verified link transition; every
    # other field and every later rewrite/delete is storage-rejected.
    verified_webhook_event_id: Mapped[str] = mapped_column(String(128),
                                                            default="", index=True)
    webhook_verified_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)


class TaxRule(Base):
    """目的国税规：增值税/GST 税率、关税率、起征点与贸易术语。

    country 为空串表示兜底规则（未单独配置的国家走它）。"""
    __tablename__ = "tax_rules"
    __table_args__ = (UniqueConstraint("tenant_id", "country"),)
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    country: Mapped[str] = mapped_column(String(2), default="")  # ISO，""=兜底
    name: Mapped[str] = mapped_column(String(128), default="")
    kind: Mapped[str] = mapped_column(String(16), default="vat")  # vat|gst|sales_tax
    rate_bps: Mapped[int] = mapped_column(Integer, default=0)      # 2000 = 20%
    duty_rate_bps: Mapped[int] = mapped_column(Integer, default=0)
    de_minimis_cents: Mapped[int] = mapped_column(Integer, default=0)
    # 低于起征点时是否连进口税一并免征；必须按目的国当期法规显式配置
    de_minimis_waives_tax: Mapped[bool] = mapped_column(default=False)
    incoterm: Mapped[str] = mapped_column(String(8), default="DDP")  # DDP|DDU
    # 标价是否已含税（欧盟 B2C 法定含税展示；美国习惯不含税）
    price_includes_tax: Mapped[bool] = mapped_column(default=False)
    shipping_taxable: Mapped[bool] = mapped_column(default=True)
    tax_id: Mapped[str] = mapped_column(String(64), default="")  # IOSS/VAT 号
    active: Mapped[bool] = mapped_column(default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)
class ProcessedWebhookEvent(Base):
    """ORDER-owned verified payment-webhook receipt and idempotency key.

    ``(provider, event_id)`` is still the business-side-effect guard, but the
    row is deliberately more than a boolean claim.  A real payment E2E gate
    must be able to prove *which signed provider delivery* was accepted,
    whether it was replayed, which shop order/payment it referred to, and how
    the handler finished -- without retaining the raw payment payload.

    The provider event id and first accepted payload digest are immutable in
    normal operation.  Duplicate deliveries only advance counters and the
    last-seen timestamp; they must never replace the original evidence or
    replay money-side effects.
    """
    __tablename__ = "processed_webhook_events"
    __table_args__ = (
        Index("ix_processed_webhook_events_order_id", "order_id"),
        Index("ix_processed_webhook_events_payment_ref", "payment_ref"),
        Index("ix_processed_webhook_events_verified_at", "verified_at"),
    )
    provider: Mapped[str] = mapped_column(String(32), primary_key=True)
    event_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    event_type: Mapped[str] = mapped_column(String(64), default="")
    # SHA-256 of the exact bytes that passed provider signature verification.
    # Legacy generic idempotency callers leave this blank; public Stripe
    # webhooks always provide a 64-character digest.
    payload_sha256: Mapped[str] = mapped_column(String(64), default="")
    # An invalid signature never creates a receipt.  A non-null timestamp is
    # therefore the durable proof that the provider verifier accepted it.
    verified_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                          nullable=True)
    # Correlation facts are deliberately IDs/references only, never raw
    # addresses, cards, or webhook JSON.
    order_id: Mapped[str] = mapped_column(String(36), default="")
    order_no: Mapped[str] = mapped_column(String(64), default="")
    checkout_session_id: Mapped[str] = mapped_column(String(128), default="")
    payment_ref: Mapped[str] = mapped_column(String(128), default="")
    refund_ref: Mapped[str] = mapped_column(String(128), default="")
    # processing | processed | ignored | retryable_failure | claimed
    processing_outcome: Mapped[str] = mapped_column(String(32),
                                                     default="claimed")
    delivery_count: Mapped[int] = mapped_column(Integer, default=1)
    duplicate_count: Mapped[int] = mapped_column(Integer, default=0)
    # A validly signed provider should never reuse an event id with a changed
    # body.  Keep the first digest and make such integrity incidents visible.
    payload_mismatch_count: Mapped[int] = mapped_column(Integer, default=0)
    processing_started_at: Mapped[datetime | None] = mapped_column(
        DateTime, nullable=True)
    processed_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                           nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                           nullable=True)
    # Deliberately a stable category rather than an exception string: receipt
    # evidence must not turn provider callbacks into an error-data sink.
    last_error: Mapped[str] = mapped_column(String(128), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)
class PaymentChannel(Base):
    """支付通道配置（二期批次 B · B6-4，batchB-plan §8.3）。

    此前「通道」= 代码里的硬编码分支 + env 里的密钥：加通道要改代码、
    换密钥要重新部署。这张表把通道变成数据；随之而来的纪律见
    ``app/security/secret_box.py`` 的三条硬规则——**密文入库、明文永不
    出库**：``secret_ciphertext`` 只在真正调用通道时解密，任何 API 响应
    只回 ``secret_masked``。

    - ``provider`` 与 ``Order.payment_provider`` 同宽（String(16)）：
      订单按这个名字路由退款，两边必须装得下同一个值。
    - ``countries`` / ``currencies``：ISO 大写列表，空 = 不限（B6-5 选路）。
    - ``priority``：同一国家命中多个通道时的次序，小者先。
    - ``key_version``：密文的信封版本（``secret_box.ENVELOPE_VERSION``），
      随掩码一起回显，轮换排查时能看出哪些行还压着旧信封。
    - ``last_error``：最近一次连通性自测/调用失败的摘要（B6-6 展示用）。
    """
    __tablename__ = "payment_channels"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    provider: Mapped[str] = mapped_column(String(16), unique=True)
    display_name: Mapped[str] = mapped_column(String(128), default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    countries: Mapped[list] = mapped_column(JSON, default=list)
    currencies: Mapped[list] = mapped_column(JSON, default=list)
    priority: Mapped[int] = mapped_column(Integer, default=100)
    secret_ciphertext: Mapped[str] = mapped_column(Text, default="")
    secret_masked: Mapped[str] = mapped_column(String(64), default="")
    key_version: Mapped[str] = mapped_column(String(8), default="")
    capabilities: Mapped[dict] = mapped_column(JSON, default=dict)
    last_error: Mapped[str] = mapped_column(Text, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)
class ReturnRequestItem(Base):
    """退货单的行级质检记录（二期批次 B · B7-1）。

    ``ReturnRequest.items`` 那份 JSON **保留不删**——它是买家申请当刻的快照，
    回答「他说要退什么」。这张表回答的是另一个问题：「实际收到了什么、能不能
    再卖」。两者职责不同，合并会让快照被后续质检覆写，申请依据就没了。

    在这之前 ``receive_return`` 直接按**申请数量**回补库存：买家申请退 3 件、
    实际寄回 1 件，库存照样加 3。质检结论没有落脚处，所以只能假设申请即事实。

    - ``received_qty``：实收件数。0 且 ``disposition`` 为空 = 尚未质检。
    - ``condition``：品相（``new`` / ``opened`` / ``damaged``），空 = 未记录。
    - ``disposition``：处置（``resell`` 转售 / ``scrap`` 报废 /
      ``refurbish`` 翻新）。**只有 resell 回补可售库存**——报废件加回库存
      就是把卖不出去的货算成可卖，超卖由此而来。
    """
    __tablename__ = "return_request_items"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    return_request_id: Mapped[str] = mapped_column(
        ForeignKey("return_requests.id"), index=True)
    order_item_id: Mapped[str] = mapped_column(String(36), index=True)
    requested_qty: Mapped[int] = mapped_column(Integer, default=0)
    received_qty: Mapped[int] = mapped_column(Integer, default=0)
    condition: Mapped[str] = mapped_column(String(16), default="")
    disposition: Mapped[str] = mapped_column(String(16), default="")
    # 该行应退金额（含税，与 items 快照的口径一致）；0 = 未单独核定
    refund_cents: Mapped[int] = mapped_column(Integer, default=0)
    note: Mapped[str] = mapped_column(String(255), default="")
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
class ReturnRequest(Base):
    """退货单（RMA）：把"退款"与"退货"这两件事接起来。

    此前批准退款和收回货物之间是断开的——钱退了，货怎么回来没人管。
    状态机（单向推进，不回退）：
        requested  买家提交，等待审核
        approved   已批准，已下发 RMA 号与退货地址，等买家寄回
        shipped    买家已回寄并填了运单号
        received   仓库已收到（此时才回补库存）
        refunded   已完成退款
        rejected   审核不通过（终态）
        cancelled  买家在寄出前撤销（终态）
    """
    __tablename__ = "return_requests"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    user_id: Mapped[str] = mapped_column(String(36), default="", index=True)
    order_id: Mapped[str] = mapped_column(ForeignKey("orders.id"), index=True)
    rma_no: Mapped[str] = mapped_column(String(32), unique=True)
    status: Mapped[str] = mapped_column(String(16), default="requested",
                                        index=True)
    reason: Mapped[str] = mapped_column(Text, default="")
    # 退货明细快照：[{"order_item_id","product_name","variant_sku","qty"}]
    items: Mapped[list] = mapped_column(JSON, default=list)
    refund_amount_cents: Mapped[int] = mapped_column(Integer, default=0)
    restock: Mapped[bool] = mapped_column(default=True)  # 收货后是否回补库存
    return_address: Mapped[dict] = mapped_column(JSON, default=dict)
    carrier: Mapped[str] = mapped_column(String(64), default="")
    tracking_no: Mapped[str] = mapped_column(String(128), default="")
    note: Mapped[str] = mapped_column(Text, default="")       # 管理端备注
    refund_id: Mapped[str] = mapped_column(String(64), default="")
    reviewed_by: Mapped[str] = mapped_column(String(36), default="")
    # The approval/rejection explanation and cross-service operation identity
    # are Order-owned facts.  They are set once when a terminal decision is
    # made and never overwritten by a retry.
    decision_reason: Mapped[str] = mapped_column(String(1000), default="")
    decision_operation_key: Mapped[str] = mapped_column(String(128), default="")
    approved_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                         nullable=True)
    shipped_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                        nullable=True)
    received_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                         nullable=True)
    refunded_at: Mapped[datetime | None] = mapped_column(DateTime,
                                                         nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 index=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now,
                                                 onupdate=now)
class ShopPromoRule(Base):
    """自动促销规则（C3-2 只落表；求值器是 C3-3）。

    kind ∈ {threshold, step, bogo, bundle, flash, member}。未知 kind 加载后
    跳过（0 折扣），不报错。payload 形状随 kind，本切片不解释。
    priority 小者先（与 payment_channels 相同）。
    """
    __tablename__ = "shop_promo_rules"
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    name: Mapped[str] = mapped_column(String(128), default="")
    kind: Mapped[str] = mapped_column(String(16), default="threshold")
    payload: Mapped[dict] = mapped_column(JSON, default=dict)
    stack_group: Mapped[str] = mapped_column(String(64), default="")
    exclusive: Mapped[bool] = mapped_column(default=False)
    starts_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    ends_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    priority: Mapped[int] = mapped_column(Integer, default=100)
    active: Mapped[bool] = mapped_column(default=True)
    # Optimistic concurrency boundary for ERP activity orchestration.
    version: Mapped[int] = mapped_column(Integer, default=1, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)


class ShopSubscription(Base):
    __tablename__ = 'shop_subscriptions'
    id: Mapped[str] = mapped_column(String(36), primary_key=True, default=uid)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    order_id: Mapped[str] = mapped_column(String(36), unique=True)
    provider_ref: Mapped[str] = mapped_column(String(128), unique=True)
    customer_ref: Mapped[str] = mapped_column(String(128))
    status: Mapped[str] = mapped_column(String(32), default='incomplete')
    period_end: Mapped[int] = mapped_column(BigInteger, default=0)
    cancel_at_period_end: Mapped[bool] = mapped_column(Boolean, default=False)
    latest_invoice: Mapped[str] = mapped_column(String(128), default='')
    latest_invoice_paid: Mapped[bool] = mapped_column(Boolean, default=False)
    access_hold: Mapped[bool] = mapped_column(Boolean, default=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=now, onupdate=now)


class ShopSubscriptionInvoice(Base):
    __tablename__ = 'shop_subscription_invoices'
    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(36), index=True)
    order_id: Mapped[str] = mapped_column(String(36), index=True)
    subscription_ref: Mapped[str] = mapped_column(String(128), index=True)
    payment_ref: Mapped[str] = mapped_column(String(128), default='')
    amount_paid: Mapped[int] = mapped_column(Integer, default=0)
    refunded_cents: Mapped[int] = mapped_column(Integer, default=0)
    currency: Mapped[str] = mapped_column(String(8), default='')
    status: Mapped[str] = mapped_column(String(32), default='draft')
    hosted_invoice_url: Mapped[str] = mapped_column(Text, default='')
    created_at: Mapped[datetime] = mapped_column(DateTime, default=now)
