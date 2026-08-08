"""表 → 逻辑库的归属注册表：垂直分库的单一事实源。

拆库不是把连接串一改就完事——真正的约束是「哪张表归谁」，以及由此推导出的
「谁不能直接查谁」。把归属集中在这里，路由层、迁移链、跨库依赖检测就都能从
同一份声明推导出来，不会各写一份然后互相漂移。

灰度路径：四个库的连接串默认全部回落到 `DATABASE_URL`，此时物理上仍是一个
库，行为与拆分前完全一致；逐个把 `*_DATABASE_URL` 指向新实例即可分批切库。
"""
from __future__ import annotations

PLATFORM = "platform"   # AI Agent 平台 + 身份 + 计费 + 风控
CATALOG = "catalog"     # 商品主数据
ORDER = "order"         # 交易、履约、售后
SUPPORT = "support"     # 客服工单

LOGICAL_DBS: tuple[str, ...] = (PLATFORM, CATALOG, ORDER, SUPPORT)

# 归属划分依据：谁写这张表，谁就拥有它。读多写少的表跟随写方，
# 读方通过 RPC + 本地冗余快照拿数据（见 app/infra/service_client.py）。
TABLE_DB: dict[str, str] = {
    # ---------------- platform ----------------
    "tenants": PLATFORM,
    "users": PLATFORM,
    "tenant_members": PLATFORM,
    "workspaces": PLATFORM,
    "workspace_members": PLATFORM,
    "oauth_identities": PLATFORM,
    "sessions": PLATFORM,
    "messages": PLATFORM,
    "runs": PLATFORM,
    "run_events": PLATFORM,
    "artifacts": PLATFORM,
    "approval_requests": PLATFORM,
    "usage_records": PLATFORM,
    "tenant_policies": PLATFORM,
    "skills": PLATFORM,
    "agent_defs": PLATFORM,
    "run_states": PLATFORM,
    "session_summaries": PLATFORM,
    "memory_items": PLATFORM,
    "sandbox_sessions": PLATFORM,
    "billing_accounts": PLATFORM,
    "usage_report_cursors": PLATFORM,
    "risk_rules": PLATFORM,
    "risk_incidents": PLATFORM,

    # ---------------- catalog ----------------
    "products": CATALOG,
    "product_variants": CATALOG,
    "product_zone_prices": CATALOG,    # 按市场 zone 的本地标价
    "shop_categories": CATALOG,
    "product_reviews": CATALOG,        # 评价挂在商品上，写入前的已购校验走 RPC
    "shop_images": CATALOG,
    "purchase_orders": CATALOG,         # 采购到仓校准商品/SKU 库存
    "purchase_order_lines": CATALOG,
    "ops_automation_runs": CATALOG,     # 低库存/汇率等运营自动化记录
    "fx_rates": CATALOG,

    # ---------------- order ----------------
    "orders": ORDER,
    "order_items": ORDER,
    "shipments": ORDER,
    "tracking_events": ORDER,
    "shop_funnel_events": ORDER,       # 转化漏斗埋点，跟随交易域
    "buyer_addresses": ORDER,
    "refund_requests": ORDER,
    "return_requests": ORDER,
    "shop_coupons": ORDER,
    "shipping_zones": ORDER,           # 运费是下单能力；Product.zone_id 降级为软引用
    "tax_rules": ORDER,
    "processed_webhook_events": ORDER,  # 支付回调幂等表，跟随交易

    # ---------------- support ----------------
    "support_tickets": SUPPORT,
    "support_messages": SUPPORT,
    "support_reply_templates": SUPPORT,
}


def db_of(target) -> str:
    """取某张表 / 某个 ORM 模型所属的逻辑库。

    未登记的表一律落到 platform：新表默认跟平台库走，比默认散落到某个业务库
    更容易在评审时被发现。
    """
    name = getattr(getattr(target, "__table__", None), "name", None) \
        or getattr(target, "__tablename__", None) \
        or str(target)
    return TABLE_DB.get(name, PLATFORM)


def tables_of(db: str) -> tuple[str, ...]:
    return tuple(sorted(t for t, d in TABLE_DB.items() if d == db))
