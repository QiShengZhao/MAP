// 后端领域模型 / API 响应的 TS 类型。与 app/domain/models.py 及 routes_*.py 对应。

export type Role = "owner" | "admin" | "member";

export interface TenantRef {
  id: string;
  name: string;
  role: Role;
  commerce_kind?: "merchant" | "self_operated";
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
  application_id: string | null;
  title?: string | null;
  created_at?: string;
}

export interface ApplicationRef {
  application_id: string;
  name: string;
}

export type RunStatus =
  | "queued"
  | "running"
  | "awaiting_approval"
  | "waiting_children"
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
  | "agent.delegation.created"
  | "agent.delegation.waiting"
  | "agent.delegation.resumed"
  | "agent.delegation.result"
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

// ── RSI operations (3C6-4, read-only operations surface) ──
export interface RsiPlaybookVersion {
  id: string;
  tenant_id: string;
  entity_id: string;
  playbook_id: string;
  version: number;
  content_snapshot: Record<string, unknown>;
  created_by: string;
  change_reason: string;
  created_at?: string | null;
}

export interface RsiDeployment {
  id: string;
  tenant_id: string;
  env: string;
  resource_key: string;
  level: string;
  change_summary: string;
  deployed_at?: string | null;
}

export interface OptimizationCandidate {
  id: string;
  candidate_key: string;
  change_type: string;
  rsi_level: string;
  target: string;
  status: string;
  score?: number | null;
  reward?: number | null;
  rank?: number | null;
  failure_reason: string;
  applied: boolean;
  human_confirmed_by: string;
  human_confirmed_at: string;
  human_confirmed_role: string;
}

export interface OptimizationJob {
  id: string;
  tenant_id: string;
  kind: string;
  status: string;
  objective_metric: string;
  objective_direction: string;
  objective_description: string;
  search_space: Record<string, unknown>;
  candidates: OptimizationCandidate[];
  created_at?: string | null;
  updated_at?: string | null;
}

export interface RsiPacingQuota {
  tenant_id: string;
  env: string;
  policy: { weekly_cap: number; interval_factor: number };
  usage: {
    window_start: string;
    window_end: string;
    deployed_count: number;
    remaining: number;
  };
}

export interface ModelRoutePolicy {
  id: string;
  tenant_id: string;
  env: string;
  target: string;
  version: number;
  status: "active" | "superseded";
  operation: "apply" | "rollback";
  weights: Record<string, number>;
  source_job_id: string;
  source_candidate_key: string;
  previous_policy_id?: string | null;
  lineage: Record<string, unknown>;
  created_by: string;
  created_at?: string | null;
  updated_at?: string | null;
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
  status: "apply" | "approved" | "active" | "suspended" | "rejected";
  commission_rate_bps: number;
  contact_email: string;
  commerce_kind: "merchant" | "self_operated";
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
  external_ref: string | null;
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
export interface AdminProduct {
  id: string;
  name: string;
  description: string;
  image_url: string;
  price_cents: number;
  currency: string;
  stock: number;
  spu_stock: number;
  safety_stock: number;
  spu_safety_stock: number;
  stock_source: "spu" | "sku";
  low_stock: boolean;
  variant_count: number;
  active_variant_count: number;
  variant_stock: number;
  weight_g: number;
  option_names: string[];
  category_id: string;
  zone_id: string | null;
  active: boolean;
  compliance_required: boolean;
  battery: boolean;
  certifications: unknown[];
  payment_provider: string;
  waffo_product_id: string;
  names: Record<string, string>;
  descriptions: Record<string, string>;
  compare_at_price_cents: number;
  tags: string[];
  created_at: string;
}
export interface AdminCategory {
  id: string;
  slug: string;
  name: string;
  names: Record<string, string>;
  description: string;
  parent_id: string;
  sort_order: number;
  active: boolean;
}
export interface AdminOrderItem { product_name: string; qty: number; unit_price_cents: number }
export interface AdminOrder {
  id: string;
  order_no: string;
  status: string;
  is_test: boolean;
  subtotal_cents: number;
  shipping_fee_cents: number;
  discount_cents: number;
  coupon_code: string;
  total_cents: number;
  currency: string;
  buyer_email: string;
  is_guest: boolean;
  address: Record<string, string>;
  items: AdminOrderItem[];
  shipment: { id: string; carrier: string; tracking_no: string; status: string } | null;
  paid_at: string | null;
  created_at: string;
}
export interface AdminCoupon {
  id: string;
  code: string;
  kind: "percent" | "fixed";
  value: number;
  min_subtotal_cents: number;
  max_uses: number;
  used_count: number;
  expires_at: string | null;
  active: boolean;
}
export interface AdminBlogPost {
  id: string;
  slug: string;
  title: string;
  excerpt: string;
  body: string;
  cover_url: string;
  author: string;
  tag: string;
  status: string;
  titles: Record<string, string>;
  excerpts: Record<string, string>;
  bodies: Record<string, string>;
  published_at: string | null;
  created_at: string;
  updated_at: string;
}
export interface BlogProductReference {
  product_id: string;
  merchant_tenant_id: string;
  variant_id: string;
}
export interface AdminContent {
  id: string;
  content_type: "banner" | "announcement" | "cms_page";
  handle: string;
  titles: Record<string, string>;
  bodies: Record<string, string>;
  image_url: string;
  link_url: string;
  sort_order: number;
  active: boolean;
  start_at: string | null;
  end_at: string | null;
  created_at: string;
  updated_at: string;
}

export interface PaymentChannel {
  id: string;
  provider: string;
  display_name: string;
  enabled: boolean;
  countries: string[];
  currencies: string[];
  priority: number;
  capabilities: Record<string, unknown>;
  secret_masked: string;
  key_version: string;
  has_secret: boolean;
  last_error: string;
  updated_at: string;
  ok?: boolean;
  error?: string;
}

export interface PaymentChannelList {
  channels: PaymentChannel[];
  secret_box_configured: boolean;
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

// ── Eval Registry（3B0-4，见 backend/app/api/routes_eval.py）──
// 三个通过率（pass_rate/visible_pass_rate/held_out_pass_rate）是
// float|null——null 表示样本不足（3B6-0 语义），前端消费方必须显示
// 「样本不足」，不得当 0 或 100% 渲染。

export interface EvalCaseRef {
  case_key: string;
  version: number;
}

export interface EvalSuite {
  id: string;
  suite_key: string;
  version: number;
  domain: string;
  description: string;
  case_refs: EvalCaseRef[];
  status: string;
  created_at: string | null;
  created_by: string | null;
}

export interface EvalSuiteDetail {
  suite_key: string;
  latest_version: number;
  versions: EvalSuite[];
}

export interface EvalRun {
  id: string;
  suite_id: string;
  run_key: string;
  trigger: string;
  change_type: string | null;
  candidate_id: string | null;
  include_held_out: boolean;
  gate_passed: boolean | null;
  pass_rate: number | null;
  visible_pass_rate: number | null;
  held_out_pass_rate: number | null;
  started_at: string | null;
  completed_at: string | null;
  decider_mode: string;
}

export interface EvalResult {
  id: string;
  run_id: string;
  case_id: string;
  evaluator_id: string;
  held_out: boolean;
  passed: boolean | null;
  soft_score: number | null;
  compliance: boolean | null;
  approval_correct: boolean | null;
  attribution_valid: boolean | null;
  self_consistency: number | null;
  action_efficiency: number | null;
  cost_tokens: number | null;
  variance: number | null;
  historical_agreement: number | null;
  violated_assertions: string[];
  evidence: Record<string, unknown>;
}

export interface EvalRunDetail extends EvalRun {
  results: EvalResult[];
}

export interface EvalThreshold {
  suite_key: string;
  configured: boolean;
  baseline_score?: number | null;
  gate_threshold?: number | null;
  variance_ceiling?: number | null;
  held_out_ratio?: number | null;
  gate_status?: string;
  frozen_reason?: string;
  frozen_at?: string | null;
  approved_by?: string | null;
  approved_at?: string | null;
}

export interface EvalGateStatus extends EvalThreshold {
  latest_suite_version: number;
  latest_run: EvalRun | null;
}

/** 三态：regressed / no_regression / insufficient_baseline（见
 * app.intelligence.eval_registry.regression 模块 docstring）。 */
export type EvalRegressionStatus =
  | "regressed"
  | "no_regression"
  | "insufficient_baseline";

export interface EvalMetricVerdict {
  metric: string;
  status: EvalRegressionStatus;
  candidate_value: number | null;
  baseline_n: number;
  baseline_mean: number | null;
  baseline_std: number | null;
  cutoff: number | null;
  detail: string;
}

export interface EvalRegressionVerdict {
  suite_key: string;
  tenant_id: string;
  run_id: string | null;
  status: EvalRegressionStatus;
  metrics: Record<string, EvalMetricVerdict>;
  min_baseline_samples: number;
  k: number;
}

/** 四态：diverged / aligned / insufficient_samples / not_applicable，
 * 外加还没有任何周报时的 no_report_yet（见
 * app.intelligence.eval_registry.divergence 模块 docstring）。 */
export type EvalDivergenceStatus =
  | "diverged"
  | "aligned"
  | "insufficient_samples"
  | "not_applicable"
  | "no_report_yet";

export interface EvalDivergenceReport {
  status: EvalDivergenceStatus;
  id?: string;
  suite_key?: string;
  domain?: string;
  report_key?: string;
  window_days?: number;
  window_start?: string | null;
  window_end?: string | null;
  eval_run_count?: number;
  eval_pass_rate?: number | null;
  prod_settled_count?: number;
  prod_hit_count?: number;
  prod_miss_count?: number;
  prod_hit_rate?: number | null;
  gap?: number | null;
  divergence_threshold?: number;
  min_settled_samples?: number;
  correlation?: number | null;
  correlation_n_buckets?: number;
  alerted?: boolean;
  gate_frozen?: boolean;
  detail?: string;
  generated_at?: string | null;
  // 只读查询时由 routes_eval.suite_divergence 合并进来的当前 gate 状态。
  gate_status?: string;
  frozen_reason?: string;
}

export interface ApiError {
  status: number;
  code?: string;
  message: string;
  detail?: unknown;
}

// ---- 标注任务（3B5-2，backend/app/api/routes_annotation.py，platform_admin 鉴权）----

export type AnnotationTaskType = "score" | "label" | "preference_pair";
export type AnnotationTaskStatus = "pending" | "claimed" | "submitted" | "expired";

/** 提交联动的 EvalRegistryResult 最小表示，仅 score/label 类提交后非空。 */
export interface AnnotationEvalResult {
  id: string;
  run_id: string | null;
  case_id: string | null;
  evaluator_id: string;
  held_out: boolean;
  passed: boolean;
  soft_score: number;
  compliance: boolean;
  approval_correct: boolean;
  attribution_valid: boolean;
  self_consistency: number;
  action_efficiency: number;
  cost_tokens: number;
  variance: number;
  historical_agreement: number;
  violated_assertions: string[];
  evidence: Record<string, unknown>;
}

export interface AnnotationTask {
  id: string;
  task_type: AnnotationTaskType;
  status: AnnotationTaskStatus;
  target_run_id: string | null;
  target_case_id: string | null;
  target_decision_id: string | null;
  instructions: string;
  claimed_by: string;
  claimed_at: string | null;
  claim_ttl_seconds: number;
  submitted_by: string;
  submitted_at: string | null;
  submission_payload: Record<string, unknown>;
  expired_at: string | null;
  eval_result_id: string | null;
  consent_scope: string;
  source: string;
  created_by: string;
  created_at: string | null;
  updated_at: string | null;
}

export interface AnnotationSubmitResult extends AnnotationTask {
  eval_result: AnnotationEvalResult | null;
}
