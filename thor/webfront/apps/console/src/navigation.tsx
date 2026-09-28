/** 平台 Admin 路由能力矩阵。
 *
 * 这里仅承载 Thor 跨租户的平台治理；Agent 的配置、运行、MCP、
 * 工作流、评测与沙箱均属于 Agent 工作台，不在平台 Admin 暴露。
 */
export type ConsoleNavGroup = "platform" | "operations";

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
    permission: "platform.users", apiMethods: ["platformUsers"], status: "ready" },
  { route: "/billing", label: "计费与配额", group: "platform", permission: "platform.billing",
    apiMethods: ["billing", "tokenUsage"], status: "ready" },
  { route: "/logs", label: "平台日志", group: "operations", permission: "platform.ops",
    apiMethods: ["logs"], status: "ready" },
  { route: "/ops", label: "服务健康", group: "operations", permission: "platform.ops",
    apiMethods: ["serverHealth", "pipelineStatus"], status: "ready" },
  { route: "/audit", label: "审计记录", group: "operations", permission: "platform.audit",
    apiMethods: ["platformRuns", "platformIncidents"], status: "ready" },
];
