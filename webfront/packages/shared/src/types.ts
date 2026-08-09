// 后端领域模型 / API 响应的 TS 类型。与 app/domain/models.py 及 routes_*.py 对应。

export type Role = "owner" | "admin" | "member";

export interface TenantRef {
  id: string;
  name: string;
  role: Role;
}

// 实测：login 只返回 token 与 tenants；tenant_id/role/is_platform_admin 在 JWT 里（tid/role/padm）。
export interface LoginResponse {
  access_token: string;
  refresh_token: string;
  token?: string;
  token_type: string;
  expires_in?: number;
  tenants: TenantRef[];
}

// access token 的 JWT 载荷。
export interface JwtPayload {
  sub: string;
  tid: string;
  role: Role;
  typ: string;
  padm?: boolean;
  exp?: number;
  iat?: number;
  jti?: string;
}

export interface RefreshResponse {
  access_token: string;
  refresh_token: string;
  token_type: string;
}

export interface Workspace {
  id: string;
  name: string;
  created_at?: string;
}

export interface Session {
  id: string;
  workspace_id: string;
  title?: string | null;
  created_at?: string;
}

export type RunStatus =
  | "queued"
  | "running"
  | "awaiting_approval"
  | "paused"
  | "completed"
  | "failed"
  | "cancelled";

export interface Run {
  id: string;
  session_id: string;
  status: RunStatus;
  usage?: Usage | null;
  error?: string | null;
  created_at?: string;
}

export interface Message {
  id: string;
  session_id?: string;
  role: "user" | "assistant" | "system";
  // 实测：content 是对象 { text }（也兼容纯字符串历史数据）。
  content: string | { text?: string; [k: string]: unknown };
  run_id?: string;
  run_status?: RunStatus;
  created_at?: string;
}

// 运行实时事件（SSE / WS 通道）。
export type RunEventType =
  | "run.started"
  | "run.paused"
  | "run.resumed"
  | "run.completed"
  | "run.failed"
  | "run.cancelled"
  | "run.budget_exceeded"
  | "model.delta"
  | "tool.call"
  | "tool.result"
  | "tool.blocked"
  | "agent.handoff"
  | "approval.required"
  | "artifact.created"
  | "ping";

export interface RunEvent<T = unknown> {
  seq: number;
  type: RunEventType;
  data: T;
}

export interface Usage {
  tokens?: { prompt?: number; completion?: number };
  cost_usd?: number;
  tool_calls?: Record<string, unknown>;
  sandbox_seconds?: number;
  by_model?: Record<string, unknown>;
  [k: string]: unknown;
}

export interface BudgetStatus {
  limit_usd?: number | null;
  used_usd?: number;
  remaining_usd?: number;
  [k: string]: unknown;
}

export interface BudgetForecast {
  series_30min?: number[];
  forecast?: { level?: "ok" | "warning" | "critical" | "emergency"; [k: string]: unknown };
  [k: string]: unknown;
}

export interface Approval {
  id: string;
  run_id: string;
  tool: string;
  args: Record<string, unknown>;
  status: "pending" | "approved" | "rejected";
  created_at?: string;
}

export interface Artifact {
  id: string;
  run_id?: string;
  session_id?: string;
  name: string;
  size?: number;
  content_type?: string;
  created_at?: string;
}

export interface Memory {
  id: string;
  scope?: string;
  key?: string;
  content: string;
  created_at?: string;
  updated_at?: string;
}

export interface Skill {
  id: string;
  name: string;
  description?: string;
  installed?: boolean;
  source?: string;
}

export interface Agent {
  id: string;
  name: string;
  model?: string;
  system_prompt?: string;
  tools?: string[];
}

export interface TenantPolicy {
  [k: string]: unknown;
}

// ── 编排（Workflow）/ MCP ──
export type WorkflowNodeType =
  | "agent" | "tool" | "condition" | "loop" | "join" | "approval"
  | "workflow";

export interface WorkflowNode {
  id: string;
  name?: string;
  type: WorkflowNodeType;
  agent_name?: string;        // agent 节点引用的 AgentDef
  prompt?: string;            // agent 节点 prompt 模板（{{nodeId.output.x}}）
  skills?: string[];          // 注入的 Skill（业务 SOP）
  mcp?: boolean;              // 是否暴露租户 MCP 业务工具
  tool_name?: string;         // tool 节点工具（内置或 mcp.<server>.<tool>）
  args?: Record<string, unknown>;
  expression?: string;        // condition 表达式
  max_turns?: number;
  retry?: number;
  position?: { x: number; y: number };
  // loop 节点：迭代列表表达式 + 最大轮数 + 展开模式/超时
  items?: string;
  max_iter?: number;
  mode?: "serial" | "parallel";  // 串行逐轮 / 并行一次展开全部轮次
  // join 节点：聚合来源 loop 节点 id + 聚合方式
  source?: string;
  aggregate?: "list" | "sum" | "avg" | "concat";  // 聚合函数
  separator?: string;           // concat 拼接分隔符
  // 循环总超时秒数（0 = 不限，超时中断）/ 审批等待超时（超时自动拒绝）
  timeout_sec?: number;
  // approval 节点：审批标题/描述/审批人
  title?: string;
  description?: string;
  approvers?: string[];
  // workflow 节点（子流程协同）：目标编排 + 参数模板 + 同步/异步
  workflow_id?: string;
  payload?: Record<string, unknown>;
  wait?: boolean;             // True=同步等待子流程；False=仅异步触发
}

export interface WorkflowEdge {
  from: string;
  to: string;
  when?: "true" | "false";   // condition 下游边
  on_error?: boolean;         // 容错边：源节点失败时走该分支
}

export interface OnCompleteLink {
  workflow_id: string;
  payload?: Record<string, unknown>;
}

export interface WorkflowDef {
  id: string;
  name: string;
  description?: string;
  nodes: WorkflowNode[];
  edges: WorkflowEdge[];
  enabled: boolean;
  on_complete?: OnCompleteLink[];  // 完成后联动触发其他编排
  created_at?: string;
  updated_at?: string;
}

export interface WorkflowNodeRun {
  node_id: string;
  node_name: string;
  node_type: string;
  status: string;             // pending/running/completed/failed/skipped
  input?: unknown;
  output?: unknown;
  attempts: number;
  iter?: number;              // 循环实例轮次（非循环节点 = 0）
  error?: string;
  started_at?: string;
  finished_at?: string;
}

export interface WorkflowRun {
  id: string;
  workflow_id: string;
  workflow_name?: string;
  status: string;             // queued/running/awaiting_approval/...
  trigger: string;            // manual / api / subworkflow / on_complete
  trigger_payload?: Record<string, unknown>;
  context?: Record<string, unknown>;
  error?: string;
  requested_by?: string;
  parent_run_id?: string;     // 子流程调用链：父 run
  parent_node_id?: string;    // 父 run 中的 workflow 节点 id
  started_at?: string;
  finished_at?: string;
  created_at?: string;
  nodes?: WorkflowNodeRun[];
}

export interface McpServerDef {
  id: string;
  name: string;
  url: string;
  headers?: Record<string, string>;
  timeout_seconds?: number;
  enabled: boolean;
  created_at?: string;
}

// ── 管理后台专用 ──
export interface Member {
  user_id: string;
  email: string;
  role: Role;
}

export interface AdminRun {
  id: string;
  session_id?: string;
  workspace_id?: string;
  status: RunStatus;
  usage?: Usage | null;
  error?: string | null;
  created_at?: string;
}

export interface AdminShop {
  id: string;
  tenant_id: string;
  store_name: string;
  store_slug: string;
  store_logo: string;
  description: string;
  status: "apply" | "approved" | "active" | "suspended";
  commission_rate_bps: number;
  contact_email: string;
  created_at: string;
  updated_at: string;
}

export interface AdminShopList {
  total: number;
  page: number;
  page_size: number;
  shops: AdminShop[];
}

// 商家提现单（平台管理端 /v1/platform/payouts）
export interface SellerPayoutRow {
  id: string;
  tenant_id: string;
  amount_cents: number;
  currency: string;
  status: "requested" | "paid" | "rejected";
  method: string;
  account_info: string;
  seller_note: string;
  admin_note: string;
  created_at: string;
  settled_at: string | null;
  store_name?: string;
}
export interface PayoutList {
  total: number;
  page: number;
  page_size: number;
  payouts: SellerPayoutRow[];
}
// 单商家结算总览（/v1/platform/shops/{tenant_id}/settlement）
export interface AdminShopSettlement {
  balance_cents: number;
  sales_cents: number;
  commission_cents: number;
  refund_cents: number;
  commission_refund_cents: number;
  payout_pending_cents: number;
  payout_paid_cents: number;
  tenant_id: string;
  recent: Array<Record<string, unknown>>;
}

export interface AuditEvent {
  seq: number;
  type: string;
  payload: Record<string, unknown>;
  created_at?: string;
}

export interface RiskRule {
  id: string;
  name: string;
  expression: string;
  action: string;
  enabled: boolean;
  platform_scope?: boolean;
  priority?: number;
}

export interface RiskIncident {
  id: string;
  rule_id?: string;
  run_id?: string;
  action: string;
  detail?: string;
  created_at?: string;
}

export interface PauseStatus {
  tenant_paused: boolean;
  pause_info?: unknown;
  pause_ttl_seconds?: number | null;
  paused_run_count?: number;
  throttle?: number | null;
}

export interface IncidentList {
  total: number;
  items: RiskIncident[];
}

export interface Sandbox {
  session_id: string;
  status: string;
  image?: string;
  created_at?: string;
}

export interface BillingOverview {
  plan: string;
  status: string;
  interval?: "month" | "year";
  seats_used?: number;
  seats_purchased?: number;
  [k: string]: unknown;
}

export interface ApiError {
  status: number;
  code?: string;
  message: string;
  detail?: unknown;
}
