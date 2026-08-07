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
