/** Admin 平台治理路由能力矩阵。F Agent 工作台暂不纳入。 */
export interface ConsoleNavItem {
  route: string;
  label: string;
  permission: string;
  apiMethods: string[];
  status: "ready" | "partial";
  icon?: string;
  end?: boolean;
}

export const CONSOLE_NAVIGATION: ConsoleNavItem[] = [
  { route: "/", label: "Dashboard", permission: "platform.read",
    apiMethods: ["dashboard"], status: "ready" },
  { route: "/users", label: "Platform Users",
    permission: "platform.users", apiMethods: ["listMembers"], status: "ready" },
  { route: "/members", label: "Team & Roles",
    permission: "platform.users",
    apiMethods: ["listMembers", "setMemberRole"], status: "ready" },
  { route: "/shops", label: "Shops", permission: "platform.shops",
    apiMethods: ["listShops"], status: "ready" },
  { route: "/billing", label: "Billing", permission: "platform.billing",
    apiMethods: ["billing"], status: "ready" },
  { route: "/payments", label: "Payment Channels",
    permission: "platform.payments",
    apiMethods: ["paymentChannels"], status: "ready" },
  { route: "/payouts", label: "Payouts", permission: "platform.finance",
    apiMethods: ["payouts"], status: "ready" },
  { route: "/risk", label: "Risk", permission: "platform.risk",
    apiMethods: ["riskRules"], status: "ready" },
  { route: "/sandboxes", label: "Sandboxes", permission: "platform.sandbox",
    apiMethods: ["listSandboxes"], status: "ready" },
  { route: "/mcp", label: "MCP", permission: "platform.mcp",
    apiMethods: ["listMcpServers"], status: "ready" },
  { route: "/workflow-governance", label: "Workflows", permission: "platform.workflow",
    apiMethods: ["listWorkflows", "listWorkflowRuns"], status: "ready" },
  { route: "/api-keys", label: "API Keys", permission: "platform.apikeys",
    apiMethods: ["listApiKeys", "createApiKey", "rotateApiKey"], status: "ready" },
  { route: "/config", label: "Agent Config", permission: "platform.config",
    apiMethods: ["policy", "listAgents", "listSkills"], status: "ready" },
  { route: "/commerce/products", label: "Commerce · Products",
    permission: "platform.commerce",
    apiMethods: ["platformProducts", "createPlatformProduct"], status: "ready" },
  { route: "/commerce/categories", label: "Commerce · Categories",
    permission: "platform.commerce",
    apiMethods: ["platformCategories", "createPlatformCategory"], status: "ready" },
  { route: "/commerce/orders", label: "Commerce · Orders",
    permission: "platform.commerce",
    apiMethods: ["platformOrders"], status: "ready" },
  { route: "/commerce/coupons", label: "Commerce · Coupons",
    permission: "platform.commerce",
    apiMethods: ["platformCoupons", "createPlatformCoupon"], status: "ready" },
  { route: "/commerce/content", label: "Commerce · Content",
    permission: "platform.commerce",
    apiMethods: ["platformContent", "createPlatformContent"], status: "ready" },
  { route: "/commerce/blog", label: "Commerce · Blog",
    permission: "platform.commerce",
    apiMethods: ["platformBlogPosts", "createPlatformBlogPost"], status: "ready" },
  { route: "/annotation", label: "Annotation", permission: "platform.annotation",
    apiMethods: ["listAnnotationTasks", "claimAnnotationTask", "submitAnnotationTask"],
    status: "ready" },
  { route: "/logs", label: "Logs & Ops", permission: "platform.ops",
    apiMethods: ["logs"], status: "ready" },
  { route: "/ops", label: "Server Health", permission: "platform.ops",
    apiMethods: ["serverHealth", "pipelineStatus", "dataHealth"], status: "ready" },
  { route: "/audit", label: "Audit Trail", permission: "platform.audit",
    apiMethods: ["platformAudit"], status: "ready" },
];
