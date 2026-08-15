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
  { route: "/users", label: "Users & Members",
    permission: "platform.users", apiMethods: ["listMembers"], status: "ready" },
  { route: "/shops", label: "Shops", permission: "platform.shops",
    apiMethods: ["listShops"], status: "ready" },
  { route: "/billing", label: "Billing", permission: "platform.billing",
    apiMethods: ["billing"], status: "ready" },
  { route: "/payment-channels", label: "Payment Channels",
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
  { route: "/workflows", label: "Workflows", permission: "platform.workflow",
    apiMethods: ["listWorkflows", "listWorkflowRuns"], status: "ready" },
  { route: "/logs", label: "Logs & Ops", permission: "platform.ops",
    apiMethods: ["logs", "opsHealth"], status: "ready" },
  { route: "/audit", label: "Audit Trail", permission: "platform.audit",
    apiMethods: ["platformAudit"], status: "ready" },
];
