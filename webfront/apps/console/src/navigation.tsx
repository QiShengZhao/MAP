/** 平台 Admin 路由能力矩阵。
 *
 * 这里仅承载跨租户的平台治理与电商监管；Agent 的配置、运行、MCP、
 * 工作流、评测与沙箱均属于 Agent 工作台，不在平台 Admin 暴露。
 */
export type ConsoleNavGroup = "platform" | "commerce" | "operations";

export interface ConsoleNavItem {
  route: string;
  label: string;
  group: ConsoleNavGroup;
  permission: string;
  apiMethods: string[];
  status: "ready" | "partial";
  icon?: string;
  end?: boolean;
}

export const CONSOLE_NAVIGATION: ConsoleNavItem[] = [
  { route: "/", label: "平台总览", group: "platform", permission: "platform.read",
    apiMethods: ["platformOverview"], status: "ready", icon: "◫" },
  { route: "/users", label: "平台用户",
    group: "platform",
    permission: "platform.users", apiMethods: ["listMembers"], status: "ready" },
  { route: "/shops", label: "商家与店铺", group: "commerce", permission: "platform.shops",
    apiMethods: ["listShops"], status: "ready" },
  { route: "/payments", label: "支付通道", group: "commerce",
    permission: "platform.payments",
    apiMethods: ["paymentChannels"], status: "ready" },
  { route: "/payouts", label: "结算与提现", group: "commerce", permission: "platform.finance",
    apiMethods: ["payouts"], status: "ready" },
  { route: "/commerce/products", label: "平台商品",
    group: "commerce",
    permission: "platform.commerce",
    apiMethods: ["platformProducts", "createPlatformProduct"], status: "ready" },
  { route: "/commerce/categories", label: "商品分类", group: "commerce",
    permission: "platform.commerce",
    apiMethods: ["platformCategories", "createPlatformCategory"], status: "ready" },
  { route: "/commerce/orders", label: "商城订单", group: "commerce",
    permission: "platform.commerce",
    apiMethods: ["platformOrders"], status: "ready" },
  { route: "/commerce/coupons", label: "平台优惠券", group: "commerce",
    permission: "platform.commerce",
    apiMethods: ["platformCoupons", "createPlatformCoupon"], status: "ready" },
  { route: "/commerce/content", label: "商城内容", group: "commerce",
    permission: "platform.commerce",
    apiMethods: ["platformContent", "createPlatformContent"], status: "ready" },
  { route: "/commerce/blog", label: "品牌内容", group: "commerce",
    permission: "platform.commerce",
    apiMethods: ["platformBlogPosts", "createPlatformBlogPost"], status: "ready" },
  { route: "/logs", label: "平台日志", group: "operations", permission: "platform.ops",
    apiMethods: ["logs"], status: "ready" },
  { route: "/ops", label: "服务健康", group: "operations", permission: "platform.ops",
    apiMethods: ["serverHealth", "pipelineStatus", "dataHealth"], status: "ready" },
  { route: "/audit", label: "审计记录", group: "operations", permission: "platform.audit",
    apiMethods: ["platformAudit"], status: "ready" },
];
