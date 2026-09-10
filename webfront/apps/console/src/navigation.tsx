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
  { route: "/screen", label: "全商城大屏", group: "commerce", permission: "platform.read", apiMethods: ["platformOverview", "listPayouts", "listAdminShops", "listPaymentChannels"], status: "ready", icon: "▣", end: true },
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
  { route: "/logs", label: "平台日志", group: "operations", permission: "platform.ops",
    apiMethods: ["logs"], status: "ready" },
  { route: "/ops", label: "服务健康", group: "operations", permission: "platform.ops",
    apiMethods: ["serverHealth", "pipelineStatus", "dataHealth"], status: "ready" },
  { route: "/audit", label: "审计记录", group: "operations", permission: "platform.audit",
    apiMethods: ["platformAudit"], status: "ready" },
];
