import type { Role } from "@shop/shared";
export type ErpDomain = "经营" | "商品" | "履约" | "客户" | "增长" | "自动化";
export interface ErpNavItem {
  route: string; label: string; section: ErpDomain; legacySection: string;
  permission: string; apiMethods: string[]; status: "ready" | "partial";
  description?: string; keywords?: string[]; icon?: string; end?: boolean;
}
export interface ErpWorkspaceTab {
  key: string; label: string; description: string; permission?: string;
  platformOnly?: boolean; secondary?: boolean;
}
export const ERP_NAVIGATION: ErpNavItem[] = [
  { route: "/screen", label: "经营大屏", section: "经营", legacySection: "经营", permission: "erp.analytics", description: "经营指挥中心：销售趋势、库存、履约与风险监控", keywords: ["大屏", "指挥中心", "看板"], apiMethods: ["statsOverview", "statsTrend", "commerceOverview", "opsHealth", "channelConnections"], status: "ready", end: true },
  { route: "/", label: "工作台", section: "经营", legacySection: "经营", permission: "erp.read", description: "今天要处理什么，下一步去哪里", apiMethods: ["statsOverview"], status: "ready", end: true },
  { route: "/exceptions", label: "异常待办", section: "经营", legacySection: "经营", permission: "erp.read", description: "跟进失败任务与经营异常", apiMethods: ["erpEvents"], status: "ready", end: true },
  { route: "/stock", label: "商品中心", section: "商品", legacySection: "商品", permission: "erp.inventory", description: "导入商品、维护规格与库存、审核上架", apiMethods: ["products"], status: "ready", end: true },
  { route: "/sourcing", label: "采购与供应", section: "商品", legacySection: "商品", permission: "erp.sourcing", description: "供应商、采购单与批发业务", apiMethods: ["suppliers"], status: "ready", end: true },
  { route: "/orders", label: "订单中心", section: "履约", legacySection: "履约", permission: "erp.fulfillment", description: "查单、售后、拆单与补发", apiMethods: ["shopOrders"], status: "ready", end: true },
  { route: "/logistics", label: "发货与物流", section: "履约", legacySection: "履约", permission: "erp.fulfillment", description: "打单、跟踪包裹与生成贸易单据", apiMethods: ["logisticsShipments"], status: "ready", end: true },
  { route: "/customers", label: "客户与客服", section: "客户", legacySection: "客户", permission: "erp.customers", description: "客户档案、客服接待、会员与通知", apiMethods: ["crmContacts"], status: "ready", end: true },
  { route: "/marketing", label: "营销运营", section: "增长", legacySection: "增长", permission: "erp.store", description: "活动、客户触达与优惠券", apiMethods: ["marketingOverview"], status: "ready", end: true },
  { route: "/store", label: "店铺与渠道", section: "增长", legacySection: "增长", permission: "erp.store", description: "入驻资料、销售渠道、结算与公共内容", apiMethods: ["erpShopProfile"], status: "ready", end: true },
  { route: "/stats", label: "经营分析", section: "经营", legacySection: "经营", permission: "erp.analytics", description: "销售趋势、经营报表与数据分析", apiMethods: ["statsOverview"], status: "ready", end: true },
  { route: "/tools", label: "系统工具", section: "自动化", legacySection: "自动化", permission: "erp.analytics", description: "系统对接、批量数据迁移与数据资产", apiMethods: ["merchantApiKeys"], status: "ready", end: true },
];
export const ERP_WORKSPACE_TABS: Record<string, ErpWorkspaceTab[]> = {
  "/stock": [
    {
      "key": "products",
      "label": "商品与 SKU",
      "description": "维护商品资料、规格、价格与销售状态"
    },
    {
      "key": "inventory",
      "label": "库存管理",
      "description": "查询库存与调整记录"
    },
    {
      "key": "listing",
      "label": "上架管理",
      "description": "将已准备好的商品刊登至销售渠道"
    },
    {
      "key": "migration",
      "label": "复制商品",
      "description": "复制本店商品至目标分类，复制品默认下架；CSV 导入在商品列表操作"
    },
    {
      "key": "collection",
      "label": "货源采集",
      "description": "采集供货商品，整理后再发布",
      "secondary": true
    },
    {
      "key": "integrity",
      "label": "库存校验",
      "description": "预留、批次与可售库存核对",
      "permission": "erp.inventory",
      "secondary": true
    },
    {
      "key": "categories",
      "label": "公共分类",
      "description": "维护商城公共分类",
      "permission": "platform.commerce",
      "platformOnly": true,
      "secondary": true
    },
    {
      "key": "review",
      "label": "商品审核",
      "description": "审核商家提交的商品与目标市场",
      "permission": "platform.commerce",
      "platformOnly": true,
      "secondary": true
    },
    {
      "key": "review-feedback",
      "label": "评价审核",
      "description": "审核买家评价并查看平台审计",
      "permission": "platform.commerce",
      "platformOnly": true,
      "secondary": true
    },
    {
      "key": "identity-links",
      "label": "同款归并治理",
      "description": "使用可审计证据维护平台主档与精确卖家 SKU 的同款关联",
      "permission": "platform.commerce",
      "platformOnly": true,
      "secondary": true
    }
  ],
  "/sourcing": [
    {
      "key": "suppliers",
      "label": "供应商",
      "description": "供应商资料与合作状态"
    },
    {
      "key": "purchase",
      "label": "采购单",
      "description": "采购、收货与补货建议"
    },
    {
      "key": "b2b",
      "label": "批发业务",
      "description": "管理企业采购与批发需求",
      "secondary": true
    }
  ],
  "/orders": [
    {
      "key": "orders",
      "label": "店铺订单",
      "description": "查看当前店铺订单与付款状态"
    },
    {
      "key": "after-sale",
      "label": "售后审批",
      "description": "处理退货与退款申请"
    },
    {
      "key": "operations",
      "label": "拆单与补发",
      "description": "修改订单、拆单与补发"
    },
    {
      "key": "platform",
      "label": "全平台订单 · 只读",
      "description": "跨商家订单汇总，不在此执行履约",
      "permission": "platform.commerce",
      "platformOnly": true,
      "secondary": true
    },
    {
      "key": "platform-after-sale",
      "label": "平台售后审核",
      "description": "跨商家真实退款与退货申请审核",
      "permission": "platform.commerce",
      "platformOnly": true,
      "secondary": true
    }
  ],
  "/logistics": [
    {
      "key": "fulfillment",
      "label": "打单发货",
      "description": "备货、生成运单并交付承运商"
    },
    {
      "key": "monitor",
      "label": "物流跟踪",
      "description": "查看包裹轨迹与异常"
    },
    {
      "key": "documents",
      "label": "贸易单据",
      "description": "生成与核对商业发票、装箱单等"
    },
    {
      "key": "carriers",
      "label": "承运商",
      "description": "维护物流服务商与运输能力",
      "secondary": true
    },
    {
      "key": "rules",
      "label": "履约规则",
      "description": "设置自动履约规则",
      "secondary": true
    },
    {
      "key": "routing",
      "label": "仓配路由",
      "description": "配置仓库与运输路线",
      "secondary": true
    }
  ],
  "/customers": [
    {
      "key": "crm",
      "label": "客户档案",
      "description": "客户资料、跟进与标签"
    },
    {
      "key": "support",
      "label": "客服接待",
      "description": "会话、工单与服务记录"
    },
    {
      "key": "members",
      "label": "会员管理",
      "description": "积分、会员与储值"
    },
    {
      "key": "notifications",
      "label": "客户通知",
      "description": "通知偏好与投递设置",
      "secondary": true
    }
  ],
  "/marketing": [
    {
      "key": "campaigns",
      "label": "活动与自动化",
      "description": "营销活动、人群与自动化流程"
    },
    {
      "key": "coupons",
      "label": "店铺优惠券",
      "description": "维护当前店铺优惠码与使用记录"
    },

  ],
  "/store": [
    { key: "shops", label: "商家与自营商城", description: "Commerce 店铺审核、冻结、抽成与自营经营账号授权", permission: "platform.commerce", platformOnly: true },
    { key: "users", label: "Commerce 用户", description: "Commerce 身份的管理员授权与账号禁用，不影响 Thor 用户", permission: "platform.commerce", platformOnly: true },
    { key: "payments", label: "支付通道", description: "Commerce 收单通道与密钥配置", permission: "platform.commerce", platformOnly: true },
    { key: "payouts", label: "提现管理", description: "跨商家提现审批与结算明细", permission: "platform.commerce", platformOnly: true },
    {
      "key": "profile",
      "label": "店铺资料",
      "description": "店铺状态、入驻与经营信息"
    },
    {
      "key": "channels",
      "label": "销售渠道",
      "description": "配置并验证销售渠道"
    },
    {
      "key": "settlement",
      "label": "结算中心",
      "description": "查看店铺结算与支付配置"
    },
    {
      "key": "content",
      "label": "商城公告与页面",
      "description": "维护公共公告、帮助与政策内容",
      "permission": "platform.commerce",
      "platformOnly": true,
      "secondary": true
    },
    {
      "key": "merchant-articles",
      "label": "商家文章",
      "description": "创建文章、关联商品并提交平台审核"
    },
    {
      "key": "articles",
      "label": "平台文章审核",
      "description": "审核商家 journal 文章并追溯来源",
      "permission": "platform.commerce",
      "platformOnly": true,
      "secondary": true
    }
  ],
  "/stats": [
    {
      "key": "overview",
      "label": "经营分析",
      "description": "查看销售表现与经营趋势"
    },
    {
      "key": "reports",
      "label": "经营报表",
      "description": "日报、转化漏斗与库存周转"
    }
  ],
  "/tools": [
    {
      "key": "integrations",
      "label": "API 与 Webhook",
      "description": "连接外部系统并管理事件订阅",
      "permission": "erp.integrations"
    },
    {
      "key": "transfer",
      "label": "数据迁移",
      "description": "批量导入与导出业务数据",
      "permission": "erp.integrations"
    },
    {
      "key": "catalog",
      "label": "数据资产",
      "description": "只读查看可用数据和关联",
      "permission": "erp.analytics"
    }
  ]
};
export const ERP_LEGACY_ROUTE_COMPAT: Record<string, string> = {
  "/reports": "/stats?tab=reports", "/trade-documents": "/logistics?tab=documents",
  "/warehouse-routing": "/logistics?tab=routing", "/inventory-integrity": "/stock?tab=integrity",
  "/members": "/customers?tab=members", "/notifications": "/customers?tab=notifications",
  "/integrations": "/tools?tab=integrations", "/data-transfer": "/tools?tab=transfer",
  "/data-catalog": "/tools?tab=catalog", "/b2b": "/sourcing?tab=b2b",
  "/commerce/products": "/stock?tab=products&from=legacy-self-products",
  "/commerce/categories": "/stock?tab=categories",
  "/commerce/orders": "/orders?tab=platform",
  "/commerce/coupons": "/marketing?tab=platform-coupons",
  "/commerce/content": "/store?tab=content",
  "/commerce/blog": "/store?tab=articles",
  "/suppliers": "/sourcing?tab=suppliers", "/purchase": "/sourcing?tab=purchase",
  "/collection": "/stock?tab=collection", "/migration": "/stock?tab=migration",
  "/listing": "/stock?tab=listing", "/products": "/stock?tab=products",
  "/inventory": "/stock?tab=inventory", "/carriers": "/logistics?tab=carriers",
  "/fulfillment": "/logistics?tab=fulfillment", "/fulfillment-rules": "/logistics?tab=rules",
  "/crm": "/customers?tab=crm", "/support": "/customers?tab=support",
  "/shop-orders": "/orders", "/after-sale": "/orders?tab=after-sale",
  "/order-operations": "/orders?tab=operations",
  "/coupons": "/marketing?tab=coupons", "/website": "/store?tab=profile",
  "/settlement": "/store?tab=settlement", "/channels": "/store?tab=channels",
  "/shops": "/store?tab=shops", "/users": "/store?tab=users",
  "/payments": "/store?tab=payments", "/payouts": "/store?tab=payouts",
  "/apac-setup": "/store?tab=channels", "/apac-payments": "/store?tab=settlement",
};


/** UI entry guards complement, never replace, server authorization. */
export function canAccessErpPermission(permission: string, role: Role, isPlatformAdmin = false): boolean {
  if (permission === "platform.commerce") return isPlatformAdmin;
  if (isPlatformAdmin) return false;
  return role === "owner" || role === "admin" || permission === "erp.read" || permission === "erp.analytics";
}
export function canAccessWorkspaceTab(route: string, tab: ErpWorkspaceTab, role: Role, isPlatformAdmin = false): boolean {
  if (route === "/customers" && tab.key === "support") return isPlatformAdmin || role === "owner" || role === "admin";
  if (tab.platformOnly && !isPlatformAdmin) return false;
  const parent = ERP_NAVIGATION.find(item => item.route === route);
  return canAccessErpPermission(tab.permission ?? parent?.permission ?? "erp.read", role, isPlatformAdmin);
}
export function canAccessErpRoute(route: string, role: Role, isPlatformAdmin = false): boolean {
  if (route === "/" && isPlatformAdmin) return true;
  const item = ERP_NAVIGATION.find(item => item.route === route);
  if (!item) return false;
  const tabs = ERP_WORKSPACE_TABS[route];
  return tabs ? tabs.some(tab => canAccessWorkspaceTab(route, tab, role, isPlatformAdmin)) : canAccessErpPermission(item.permission, role, isPlatformAdmin);
}
export function erpSearchEntries(role: Role, isPlatformAdmin = false): ErpNavItem[] {
  return ERP_NAVIGATION.filter(item => canAccessErpRoute(item.route, role, isPlatformAdmin)).flatMap(item => [item, ...(ERP_WORKSPACE_TABS[item.route] ?? []).filter(tab => canAccessWorkspaceTab(item.route, tab, role, isPlatformAdmin)).map(tab => ({ ...item, route: `${item.route}?tab=${tab.key}`, label: tab.label, description: `${item.label} · ${tab.description}`, permission: tab.permission ?? item.permission }))]);
}
export function searchErpNavigation(query: string, items: ErpNavItem[] = ERP_NAVIGATION): ErpNavItem[] {
  const terms = query.trim().toLocaleLowerCase().split(/\s+/).filter(Boolean);
  if (!terms.length) return items;
  const matches = items.filter(item => {
    const text = `${item.label} ${item.description ?? ""} ${item.route} ${(item.keywords ?? []).join(" ")}`.toLocaleLowerCase();
    return terms.every(term => text.includes(term));
  });
  // Prefer direct destinations over parent keywords inherited by every child.
  const rank = (item: ErpNavItem) => {
    const label = item.label.toLocaleLowerCase();
    if (label === terms.join(" ")) return 0;
    return terms.every(term => label.includes(term)) ? 1 : 2;
  };
  return matches.sort((a, b) => rank(a) - rank(b));
}
