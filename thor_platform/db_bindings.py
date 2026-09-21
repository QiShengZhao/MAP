"""表 → 逻辑库的归属注册表：垂直分库的单一事实源。

拆库不是把连接串一改就完事——真正的约束是「哪张表归谁」，以及由此推导出的
「谁不能直接查谁」。把归属集中在这里，路由层、迁移链、跨库依赖检测就都能从
同一份声明推导出来，不会各写一份然后互相漂移。

灰度路径：只有显式设置 `DB_ALLOW_SHARED_FALLBACK=true` 才允许连接串回落到
`DATABASE_URL`（适用于开发/测试或受控迁移）；生产进程只注入本域 URL，访问
未配置外域时由 ``infra.db.url_of`` fail closed。
"""
from __future__ import annotations

PLATFORM = "platform"   # AI Agent 平台 + 身份 + 计费 + 风控
AGENT_CONTROL = "agent_control"  # Agent integration/control-plane authority
CATALOG = "catalog"     # 商品主数据
ORDER = "order"         # 交易、履约、售后
SUPPORT = "support"     # 客服工单
ERP = "erp"             # 供应链、库存、渠道与 CRM

LOGICAL_DBS: tuple[str, ...] = (
    PLATFORM, AGENT_CONTROL, CATALOG, ORDER, SUPPORT, ERP)

# 归属划分依据：谁写这张表，谁就拥有它。读多写少的表跟随写方，
# 读方通过 RPC + 本地冗余快照拿数据（见 app/infra/service_client.py）。
TABLE_DB: dict[str, str] = {
    "marketplace_products": CATALOG,
    "marketplace_offers": CATALOG,
    "marketplace_offer_audits": CATALOG,
    "marketplace_identity_link_audits": CATALOG,
    "platform_category_mappings": CATALOG,
    "shop_blog_product_links": CATALOG,
    "shop_saved_searches": CATALOG,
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
    "execution_invocations": PLATFORM,
    "execution_dispatch_outbox": PLATFORM,
    "execution_waits": PLATFORM,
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
    # Waffo subscription idempotency must commit with BillingAccount.  Shop
    # payment webhook receipts remain ORDER-owned processed_webhook_events.
    "billing_webhook_receipts": PLATFORM,
    "api_keys": PLATFORM,              # new-api 调用密钥（一租户多 key）
    # 批次 D · D5：agent 服务账号是身份域，随平台库（鉴权在平台会话）。
    "agent_service_accounts": PLATFORM,
    "usage_report_cursors": PLATFORM,
    # RSI 部署史（二期收口批次）：pacing 的两条限速规则要读的历史，随
    # 平台库——RSI 是引擎/平台级治理概念，不属于任何单一业务域。
    "rsi_deployment_records": PLATFORM,
    # 版本表（3A0-4，P4 不可追溯项）：AgentDef/WorkflowDef/Skill 更新时
    # 自动落版本行 + Playbook YAML 加载态的持久化 Authority。随平台库——
    # 与它们各自的主表同库同性质，不属于任何业务域。
    "agent_versions": PLATFORM,        # lane P 3A0-4
    "workflow_versions": PLATFORM,     # lane P 3A0-4
    "skill_versions": PLATFORM,        # lane P 3A0-4
    "playbooks": PLATFORM,             # lane P 3A0-4
    # GuardTarget 持久化（3A0-8b）：随平台库——与 rsi_deployment_records/
    # eval_registry_* 同性质，RSI 守护指标是引擎/平台级治理概念，不属于
    # 任何单一业务域。写方是 packs/commerce 各 round 文件（各自开
    # session_for(PLATFORM)），读方是 scheduling.guard_metrics_job 定时器
    # （同样 session_for(PLATFORM)）。
    "guard_targets": PLATFORM,         # lane P 3A0-8b
    # Metric Registry is platform-wide; tenant/env are query dimensions, not
    # registry storage columns.
    "metric_specs": PLATFORM,          # lane P 3I0
    "metric_versions": PLATFORM,       # lane P 3I0 append-only history
    "risk_rules": PLATFORM,
    "risk_incidents": PLATFORM,
    "workflow_defs": PLATFORM,       # 编排定义/运行记录/节点执行 + MCP 连接
    "workflow_runs": PLATFORM,
    "workflow_node_runs": PLATFORM,
    "mcp_server_defs": PLATFORM,
    "seller_shops": PLATFORM,        # 商家店铺门面：随租户，平台管理端入驻审核
    # ERP Agent 编排：随 ERP 域（访问方全部在 shop_erp，ERP 会话）
    "erp_agent_runs": ERP,
    "erp_agent_actions": ERP,
    "erp_agent_approvals": ERP,
    "erp_agent_memories": ERP,
    "erp_outbox_events": ERP,
    "erp_audit_events": ERP,
    "erp_t15_signal_outbox": ERP,
    # Agent 决策/结果由 Agent 内部 API 持久化，随 PLATFORM 权威库；ERP
    # 只能通过 AgentClient RPC 写入，不能用自身会话直写这些模型。
    "agent_decisions": PLATFORM,
    "decision_outcomes": PLATFORM,
    # Outcome and its delivery intent commit atomically on PLATFORM; a
    # retrying DTO-only relay hands the event to the ERP-owned outbox.
    "decision_outcome_event_outbox": PLATFORM,
    # 外生冲击持久化（3A0-8b，顺手处理 settler.py 同款"零调用方"问题）。
    # 概念上与 guard_targets 同属治理概念，但**唯一读方**
    # （intelligence.outcome.settler._active_shock）与决策结算同属平台治理
    # 事务，因此随 PLATFORM，避免结算器跨库读取权威输入。
    "exogenous_shocks": PLATFORM,       # lane P 3A0-8b
    # 轨迹归档由 backend/app/scheduling/scheduler.py 的平台会话写，故随平台。
    "agent_trajectories": PLATFORM,
    "eval_cases": PLATFORM,
    # EvalRegistry 持久化模型层（三期批次 3B0-1，app.domain.eval_models）：
    # 11 实体合并落成的 6 张表，全部随平台库——Eval 是引擎/平台级治理
    # 概念（RSI 门禁 + 人类改动回归床 + Domain Pack 校验），不属于任何
    # 单一业务域，判定权威仍是 agent.engine.contracts.Score.gate()。
    "eval_registry_suites": PLATFORM,      # lane P / 3B0-1
    "eval_registry_cases": PLATFORM,       # lane P / 3B0-1
    "eval_registry_evaluators": PLATFORM,  # lane P / 3B0-1
    "eval_registry_runs": PLATFORM,        # lane P / 3B0-1
    "eval_registry_results": PLATFORM,     # lane P / 3B0-1
    "eval_registry_thresholds": PLATFORM,  # lane P / 3B0-1
    # Eval-prod 背离监控周报（三期批次 3B2-1，app.domain.eval_models.
    # EvalRegistryDivergenceReport）：判定读取跨 CATALOG（agent_decisions/
    # decision_outcomes）与 PLATFORM（eval_registry_runs）两库，但判定
    # 结论本身随 PLATFORM——与上面六张 eval_registry_* 表同一治理概念，
    # 见该模型 docstring。
    "eval_registry_divergence_reports": PLATFORM,  # lane P / 3B2-1

    # RewardSpec（三期批次 3B3-1，app.domain.reward_models）：Evaluation 与
    # Reward 分离（§13）——Reward 是优化算法用的目标信号，与 Eval 同性质
    # 随平台库（引擎/平台级治理概念,不属于任何单一业务域）；改动整表都是
    # L-X 禁改区（ADR-10，见 agent.engine.rsi.guard.ProtectedResource.
    # REWARD_SPEC），唯一合法写入通路是 app.infra.reward_repo.
    # apply_reward_update。
    "reward_specs": PLATFORM,              # lane P / 3B3-1

    # RewardRecord（三期批次 3B3-2，app.domain.reward_models）：Reward 计算
    # 窄通路的落点——EvalResult + DecisionOutcome → reward → reward_records。
    # 随平台库，与 reward_specs/eval_registry_* 同性质（引擎/平台级治理，
    # 不属于任何单一业务域）。这是 D 线 3I 建 fact_rewards 前的 PG 暂存
    # （与 3B4-3「Hard Example 先落 PG 待迁清单」同精神），唯一合法写入
    # 通路是 agent.intelligence.reward.compute.persist_reward。
    "reward_records": PLATFORM,            # lane P / 3B3-2

    # AnnotationTask（三期批次 3B5-1，app.domain.annotation_models）：标注
    # 任务分发/领取/提交，随平台库——标注员是平台侧人力，任务与
    # eval_registry_*/reward_* 同性质（引擎/平台级治理概念，不属于任何
    # 单一业务域），score/label 提交联动写 eval_registry_results（同库，
    # 见该模型 docstring）。
    "annotation_tasks": PLATFORM,          # lane P / 3B5-1

    # PreferencePair（三期批次 3B5-3，app.domain.preference_models）：
    # Preference Pool 暂存表（PG 待迁 3E Dataset Registry 清单，与
    # reward_records/annotation_tasks 同精神），随平台库——两条入池通路
    # （auto_rejection/human_annotation）产出的都是治理/评测侧概念，不属于
    # 任何单一业务域，origin_case_id/origin_task_id 分别指向同随 PLATFORM
    # 的 eval_registry_cases/annotation_tasks（见该模型 docstring）。
    "preference_pairs": PLATFORM,          # lane P / 3B5-3

    # LineageEdge（三期批次 3A6-1，app.domain.lineage_models，ADR-22）：
    # 通用血缘边表，随平台库——与 eval_registry_*/reward_*/guard_targets
    # 同性质（治理/可观测性概念，不属于任何单一业务域）。src_id/dst_id
    # 裸字符串、不建物理外键（血缘链横跨全部逻辑库与未来 Doris/Lake，见
    # 该模型模块 docstring）。已知限制：首批写入方①
    # （intelligence.outcome.settler._backfill_trajectory）经 CATALOG 会话
    # 写入本表——分库前物理上仍是同一个库，安全；分库当天需连带收敛（与
    # guard_targets/exogenous_shocks 等既有「暂时同库」先例同一处境）。
    "lineage_edges": PLATFORM,             # lane P / 3A6-1

    # OptimizationJob / Candidate（三期批次 3C0-1，app.domain.
    # optimization_models，ADR-12 草案）：统一优化任务与候选实体的落点，
    # 随平台库——与 rsi_deployment_records/reward_records 同性质（引擎/
    # 平台级治理概念，不属于任何单一业务域）。唯一合法写入通路是
    # app.infra.optimization_repo.persist_job；candidate 行含转-4 审计
    # 三要素列（human_confirmed_by/at/role）与 3D 钩子 experiment_id。
    "optimization_jobs": PLATFORM,         # lane E / 3C0-1
    "optimization_candidates": PLATFORM,   # lane E / 3C0-1
    # Experiment Service authority (3D0/3D1), all platform governance data.
    "experiments": PLATFORM,
    "experiment_variants": PLATFORM,
    "experiment_assignments": PLATFORM,
    "experiment_guardrail_metrics": PLATFORM,
    "experiment_stop_conditions": PLATFORM,
    "experiment_holdout_members": PLATFORM,
    "experiment_shadow_decisions": PLATFORM,  # lane P / 3D2
    "experiment_reports": PLATFORM,           # lane P / 3D2
    # Dataset Registry metadata authority (3E0-1).  Dataset bytes stay in the
    # immutable Lake; these four tables are platform governance metadata.
    "datasets": PLATFORM,
    "dataset_versions": PLATFORM,
    "dataset_splits": PLATFORM,
    "dataset_samples": PLATFORM,
    # Model Registry authority (3E3-1): identity/version/evidence/deployment
    # metadata is platform governance data; model bytes remain in the artifact
    # store and are referenced by immutable URIs.
    "models": PLATFORM,
    "model_versions": PLATFORM,
    "model_artifacts": PLATFORM,
    "model_capabilities": PLATFORM,
    "model_benchmarks": PLATFORM,
    "model_costs": PLATFORM,
    "model_providers": PLATFORM,
    "model_deployments": PLATFORM,
    "model_route_policies": PLATFORM,
    # Training metadata authority (3E4-1); execution remains external to the
    # platform process and model bytes remain in the model artifact store.
    "training_jobs": PLATFORM,
    "training_configs": PLATFORM,
    "training_datasets": PLATFORM,
    "training_runs": PLATFORM,
    "training_checkpoints": PLATFORM,
    "training_metrics": PLATFORM,
    "training_artifacts": PLATFORM,

    # 3H5 durable deletion-request coordination.  These are secret-free
    # governance receipts, not the physical PG/Lake/Doris/Dataset targets.
    "deletion_request_ledger": PLATFORM,
    "deletion_layer_ledger": PLATFORM,
    "dataset_version_deletion_governance": PLATFORM,
    "dataset_published_object_inventory": PLATFORM,
    # 0152 durable publication idempotency/replay authority.  It stores only
    # hashes and receipt metadata; Factory sample payloads never enter it.
    "dataset_publication_requests": PLATFORM,

    # 3J0-4 Agent Control Plane authority. ERP/Admin consume contracts/RPC;
    # they must not import these ORM tables directly.
    "agent_control_applications": AGENT_CONTROL,
    "agent_control_capabilities": AGENT_CONTROL,
    "agent_control_data_sources": AGENT_CONTROL,
    "agent_control_connectors": AGENT_CONTROL,
    "agent_control_bindings": AGENT_CONTROL,
    "agent_control_access_policies": AGENT_CONTROL,
    "agent_control_audit_events": AGENT_CONTROL,

    # ---------------- catalog ----------------
    "products": CATALOG,
    # 搜索同义词（C1-4）：catalog 查询展开，ERP 经服务层写入
    "shop_search_synonyms": CATALOG,
    # C4 商品模型：类目属性 / 商品属性赋值 / 捆绑子件 / 商品关系
    "shop_attribute_defs": CATALOG,
    "product_attributes": CATALOG,
    "product_bundle_items": CATALOG,
    "product_relations": CATALOG,
    # C5 店铺装修：CMS 页面 A/B 版本
    "erp_website_page_variants": ERP,
    "erp_storefront_page_drafts": ERP,
    "erp_storefront_page_releases": ERP,
    "erp_storefront_previews": ERP,
    "erp_storefront_publication_schedules": ERP,
    # C6 评价 UGC：商品 Q&A 与评价邀请幂等表
    "product_questions": CATALOG,
    "product_answers": CATALOG,
    "review_invite_outbox": CATALOG,
    "stock_adjustment_idempotencies": CATALOG,
    "product_variants": CATALOG,
    "product_zone_prices": CATALOG,    # 按市场 zone 的本地标价
    "shop_categories": CATALOG,
    "product_reviews": CATALOG,        # 评价挂在商品上，写入前的已购校验走 RPC
    "shop_images": CATALOG,
    # 店铺内容与前台营销：写方都是买家前台（shop_catalog 服务），
    # 且心愿单/合集要与商品同库连查，跟随 catalog 而非另立门户
    "shop_blog_posts": CATALOG,
    "platform_contents": CATALOG,  # 平台前台内容，目录域只读消费
    "shop_newsletter_subscribers": CATALOG,
    "shop_referrals": CATALOG,
    "shop_wishlist_items": CATALOG,
    "purchase_orders": CATALOG,         # 采购到仓校准商品/SKU 库存
    "purchase_order_lines": CATALOG,
    "ops_automation_runs": CATALOG,     # 低库存/汇率等运营自动化记录
    "fx_rates": CATALOG,
    # 汇率生效期历史（B5-2）：必须与 fx_rates 同库——两者总是一起读写
    # （改汇率＝封存旧段 + 覆写当前值），拆开就成了跨库事务。
    "fx_rate_history": CATALOG,
    # ERP 商家运营域（shop_erp）：商品扩展/供应链/采集/上架/网站
    "erp_suppliers": ERP,
    "erp_product_extras": ERP,
    "erp_warehouses": ERP,
    "erp_inventory": ERP,
    "erp_stock_movements": ERP,
    # 批次 D · D3 库存完整性
    "erp_presale_windows": ERP,
    "erp_backorders": ERP,
    "erp_inventory_lots": ERP,
    "erp_lot_allocations": ERP,
    # 批次 D · D6 数据迁入迁出与站点绑定
    # D6 job state is owned by the ERP data-transfer service.  ProductImportRef
    # is the one exception: Catalog owns the idempotency authority because it
    # is written together with the product and is consumed by Catalog RPC.
    "data_import_batches": ERP,
    "product_import_refs": CATALOG,
    "data_export_jobs": ERP,
    "shop_site_bindings": ERP,
    # 批次 E · E4 亚太支付/税务/承运商路由
    "payment_methods": ORDER,
    "apac_tax_rules": ORDER,
    "apac_carrier_routes": ERP,
    "apac_setup_requests": ERP,
    # 批次 E · E1 通知（支持域）
    # APAC notification configuration/outbox is only written by shop_erp;
    # keep it with the ERP workflow that owns dispatch and retries.
    "notification_providers": ERP,
    "notification_preferences": ERP,
    "notification_messages": ERP,
    # 批次 E · E2 会员 / E3 B2B
    "customer_profiles": ERP,
    "customer_points_ledgers": ERP,
    "customer_store_credits": ERP,
    "customer_subscriptions": ERP,
    "subscription_billing_receipts": ERP,
    "b2b_price_tiers": ERP,
    "b2b_quote_requests": ERP,
    "b2b_quote_lines": ERP,
    "erp_product_images": ERP,
    "erp_collection_tasks": ERP,
    "erp_migration_tasks": ERP,
    "erp_listing_tasks": ERP,
    "erp_channel_listings": ERP,
    "erp_channel_connections": ERP,
    "erp_channel_stores": ERP,
    "erp_replenishment_plans": ERP,
    "erp_source_snapshots": ERP,
    "erp_supplier_offers": ERP,
    "erp_supplier_offer_prices": ERP,
    "erp_purchase_orders": ERP,
    "erp_purchase_items": ERP,
    "erp_trade_documents": ERP,
    "erp_purchase_reconciliations": ERP,
    "erp_purchase_shipments": ERP,
    "erp_purchase_returns": ERP,
    "erp_purchase_inspections": ERP,
    "erp_supplier_follow_up_tasks": ERP,
    "erp_supplier_webhook_events": ERP,
    "erp_carriers": ERP,
    "erp_website_sites": ERP,
    "erp_website_pages": ERP,
    "erp_website_i18n": ERP,
    "erp_website_seo": ERP,
    # 批次 D · D4 商户开放 API + Webhook
    "merchant_api_keys": ERP,
    "webhook_subscriptions": ERP,
    "webhook_deliveries": ERP,
    # ERP CRM（跨境 B2B 客户管理 + Agent 智能）
    "crm_accounts": ERP,
    "crm_contacts": ERP,
    "crm_pipelines": ERP,
    "crm_pipeline_stages": ERP,
    "crm_deals": ERP,
    "crm_deal_stage_history": ERP,
    "crm_interactions": ERP,
    "crm_tasks": ERP,
    "crm_property_definitions": ERP,
    "crm_saved_views": ERP,
    # ERP 营销控制面：事件、许可、Campaign/Flow 与投递审计都由
    # shop-erp 的 ERP 会话读写。必须显式登记，否则拆库 bootstrap 不会
    # 创建这些表，schema-prune 还会把它们当作外域表删除。
    "erp_marketing_segments": ERP,
    "erp_marketing_templates": ERP,
    "erp_marketing_template_revisions": ERP,
    "erp_marketing_campaigns": ERP,
    "erp_marketing_flows": ERP,
    "erp_marketing_flow_enrollments": ERP,
    "erp_marketing_deliveries": ERP,
    "erp_marketing_events": ERP,
    "erp_marketing_provider_feedback_receipts": ERP,
    "erp_marketing_consents": ERP,
    "erp_marketing_consent_history": ERP,

    # ---------------- order ----------------
    "orders": ORDER,
    "order_items": ORDER,
    "shop_subscriptions": ORDER,
    "shop_subscription_invoices": ORDER,
    # 批次 D · 订单操作审计（拆单/合单/改址/改品/补发）
    "order_operations": ORDER,
    "shipments": ORDER,
    # 必须与 shipments / order_items 同库：B2-3 在同一事务里同时写运单明细和
    # OrderItem.shipped_qty，跨库就没有事务可言，明细与汇总会对不上账。
    "shipment_items": ORDER,
    "tracking_events": ORDER,
    "shop_funnel_events": ORDER,       # 转化漏斗埋点，跟随交易域
    "shop_sessions": ORDER,            # 会话级归因聚合，跟随漏斗事件
    "analytics_events": ORDER,         # 统一埋点（买家 + 商家），跟随交易域
    # Consent authority must share the event transaction and survive withdrawal.
    "shop_analytics_consent_receipts": ORDER,
    # 搜索词需求信号（C0）：跟漏斗走 ORDER——写入点是 /v1/shop/track，
    # catalog 的 list_products 知道 total 但不能直写外域表。
    "shop_search_queries": ORDER,
    "buyer_addresses": ORDER,
    "refund_requests": ORDER,
    # Provider-confirmed refund evidence must commit atomically with Order
    # counters, settlement reversal, and state transitions.
    "payment_refund_receipts": ORDER,
    "return_requests": ORDER,
    # 行级质检记录（B7-1）：与 return_requests 同库——收货与质检是一个事务
    "return_request_items": ORDER,
    "shop_coupons": ORDER,
    # 自动促销规则（C3-2）：与 shop_coupons 同库——apply_promos 在同一
    # ORDER 会话里加载窗口内规则；求值器是 C3-3，本切片只落表。
    "shop_promo_rules": ORDER,
    "shipping_zones": ORDER,           # 运费是下单能力；Product.zone_id 降级为软引用
    "tax_rules": ORDER,
    # 商家分账：台账流水与提现单跟随交易（多商家结算）
    "seller_ledger_entries": ORDER,
    "seller_payouts": ORDER,
    "processed_webhook_events": ORDER,  # 支付回调幂等表，跟随交易
    "order_erp_stock_outbox": ORDER,    # 订单事务内可靠投递 ERP 库存 RPC
    "checkout_sagas": ORDER,            # Checkout 库存/支付跨服务补偿协调
    "b2b_order_handoffs": ORDER,        # Approved B2B quote handoff coordinator
    "subscription_order_handoffs": ORDER,  # Subscription invoice coordinator
    "order_domain_events": ORDER,      # 订单事务内可靠发布领域事实
    # 支付通道配置（B6-4）：与 shipping_zones / tax_rules 同理——收款选路
    # 是下单能力，管理端低频写、交易域逐单读（B6-5 的 get_payment_provider
    # 拿调用方会话查它），跟随交易域才不会让每笔下单跨库。
    "payment_channels": ORDER,
    # ERP 自己的拣货/打单批次编排状态；订单与运单事实仍归 ORDER，ERP 通过 RPC
    # 推进。把这两张放 ORDER 会导致 shop-erp 的 ERP 会话在物理分库后直接缺表。
    "erp_fulfillment_batches": ERP,
    "erp_fulfillment_items": ERP,
    "erp_fulfillment_rules": ERP,
    "erp_fulfillment_sagas": ERP,
    # Provider-issued label receipts are ERP-owned evidence.  Order keeps the
    # shopper-facing Shipment record; ERP only retains its returned ID on the
    # coordinating saga and never cross-queries the Order database.
    "erp_yunexpress_booking_receipts": ERP,

    # ---------------- support ----------------
    "support_read_states": SUPPORT,
    "support_tickets": SUPPORT,
    "support_messages": SUPPORT,
    "support_reply_templates": SUPPORT,
    # 批次 E · E1 通知中心多通道
    "notification_providers": ERP,
    "notification_preferences": ERP,
    "notification_messages": ERP,
    # 3I4 数据质量规则/运行/告警：平台治理事实源
    "data_quality_rules": PLATFORM,
    "data_quality_runs": PLATFORM,
    "data_quality_alerts": PLATFORM,
    # 3I6-2 订阅定义与通知 outbox 同属支持域
    "report_subscriptions": SUPPORT,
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
