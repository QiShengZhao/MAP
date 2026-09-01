import type { Role } from "@map/shared";

/** 电商工作台路由能力矩阵：页面、权限、后端 API 资源统一登记。 */
export interface ErpNavItem {
  route: string;
  label: string;
  section: "经营" | "履约" | "客户" | "渠道" | "扩展";
  permission: string;
  apiMethods: string[];
  status: "ready" | "partial";
  icon?: string;
  end?: boolean;
}

export const ERP_NAVIGATION: ErpNavItem[] = [
  { route: "/", label: "经营总览", section: "经营", permission: "erp.read",
    apiMethods: ["overview"], status: "ready" },
  { route: "/sourcing", label: "采购与供应", section: "经营",
    permission: "erp.sourcing", apiMethods: ["listSuppliers", "listPurchase"],
    status: "ready" },
  { route: "/stock", label: "SPU / SKU 商品中心", section: "经营",
    permission: "erp.inventory", apiMethods: ["listProducts", "listInventory"],
    status: "ready" },
  { route: "/logistics", label: "物流与履约", section: "履约",
    permission: "erp.fulfillment",
    apiMethods: ["listCarriers", "listFulfillment", "fulfillmentRules"], status: "ready" },
  { route: "/order-operations", label: "订单处理", section: "履约",
    permission: "erp.fulfillment",
    apiMethods: ["splitOrder", "reshipOrder", "changeOrderAddress"],
    status: "ready" },
  { route: "/warehouse-routing", label: "仓配路由", section: "履约",
    permission: "erp.fulfillment",
    apiMethods: ["apacCarrierRoutes", "saveApacCarrierRoute"],
    status: "ready" },
  { route: "/inventory-integrity", label: "库存完整性", section: "履约",
    permission: "erp.inventory",
    apiMethods: ["inventorySellable", "allocateLot", "registerBackorder", "setPresaleWindow"],
    status: "ready" },
  { route: "/customers", label: "客户与客服", section: "客户",
    permission: "erp.customers",
    apiMethods: ["listCustomers", "listTickets"], status: "ready" },
  { route: "/marketing", label: "营销运营", section: "渠道", permission: "erp.store",
    apiMethods: ["marketingOverview", "marketingSegments", "marketingCampaigns", "marketingFlows"], status: "ready" },
  { route: "/members", label: "会员与忠诚度", section: "客户",
    permission: "erp.customers",
    apiMethods: ["adjustCustomerPoints", "adjustStoreCredit", "createCustomerSubscription"],
    status: "ready" },
  { route: "/b2b", label: "B2B定价", section: "客户",
    permission: "erp.customers",
    apiMethods: ["saveB2bPriceTier", "createB2bQuote"],
    status: "ready" },
  { route: "/notifications", label: "客户通知", section: "客户",
    permission: "erp.customers",
    apiMethods: ["notificationPreference", "notificationProvider", "enqueueNotification"],
    status: "ready" },
  { route: "/store", label: "店铺与渠道", section: "渠道",
    permission: "erp.store",
    apiMethods: ["shopProfile", "websiteSites", "channels"], status: "ready" },
  { route: "/apac-setup", label: "亚太市场配置", section: "渠道",
    permission: "erp.apac",
    apiMethods: ["apacSetupSchema", "apacSetup"], status: "ready" },
  { route: "/apac-payments", label: "亚太支付", section: "渠道",
    permission: "erp.apac",
    apiMethods: ["apacPaymentMethods", "saveApacPaymentMethod"],
    status: "ready" },
  { route: "/integrations", label: "API与Webhook", section: "渠道",
    permission: "erp.integrations",
    apiMethods: ["merchantApiKeys", "webhookSubscriptions"],
    status: "ready" },
  { route: "/data-transfer", label: "数据迁移", section: "渠道",
    permission: "erp.integrations",
    apiMethods: ["importData", "exportData", "bindSite"],
    status: "ready" },
  { route: "/stats", label: "经营分析", section: "扩展", permission: "erp.analytics",
    apiMethods: ["overviewStats"], status: "ready" },
  { route: "/reports", label: "经营报表", section: "扩展", permission: "erp.analytics",
    apiMethods: ["merchantDailyReport", "conversionFunnelReport", "inventoryTurnoverReport"], status: "ready", icon: "▤" },
  { route: "/data-catalog", label: "数据资产（只读）", section: "扩展", permission: "erp.analytics",
    apiMethods: ["dataCatalog", "dataCatalogLineage"], status: "ready", icon: "◇" },
  { route: "/agent", label: "自动化任务", section: "扩展", permission: "erp.agent",
    apiMethods: ["listAgentRuns"], status: "partial" },
];

/** 前端只负责收敛入口；每个 API 仍由后端按角色做最终授权。 */
export function canAccessErpPermission(permission: string, role: Role): boolean {
  if (role === "owner" || role === "admin") return true;
  return permission === "erp.read" || permission === "erp.analytics";
}
