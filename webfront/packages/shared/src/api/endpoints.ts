import type { ApiClient } from "./client";
import type {
  AdminBlogPost,
  AdminCategory,
  AdminContent,
  AdminCoupon,
  AdminOrder,
  AdminProduct,
  AdminRun,
  AdminShopList,
  AdminShopSettlement,
  Agent,
  AnnotationSubmitResult,
  AnnotationTask,
  AnnotationTaskType,
  Approval,
  Artifact,
  AuditEvent,
  BillingOverview,
  BudgetForecast,
  BudgetStatus,
  EvalDivergenceReport,
  EvalGateStatus,
  EvalRegressionVerdict,
  EvalRun,
  EvalRunDetail,
  EvalSuite,
  EvalSuiteDetail,
  LoginResponse,
  McpServerDef,
  Member,
  Memory,
  Message,
  PauseStatus,
  PaymentChannel,
  PaymentChannelList,
  PayoutList,
  RiskIncident,
  RiskRule,
  Role,
  Run,
  Sandbox,
  SellerPayoutRow,
  Session,
  Skill,
  TenantPolicy,
  Usage,
  WorkflowDef,
  WorkflowRun,
  Workspace,
  OptimizationJob,
  RsiDeployment,
  RsiPlaybookVersion,
  RsiPacingQuota,
  ModelRoutePolicy,
} from "../types";

/** 面向终端用户的端点（get_auth）。 */
export function userApi(api: ApiClient) {
  return {
    // auth
    login: (email: string, password: string, tenantId?: string) =>
      api.post<LoginResponse>("/v1/auth/login", { email, password, tenant_id: tenantId }, { anonymous: true }),
    // 注册只返回 { user_id, tenant_id }，不含 token —— 调用方需随后 login。
    register: (email: string, password: string, tenantName: string) =>
      api.post<{ user_id: string; tenant_id: string }>(
        "/v1/auth/register",
        { email, password, tenant_name: tenantName },
        { anonymous: true },
      ),
    logout: () => api.post<void>("/v1/auth/logout"),
    switchTenant: (tenantId: string) =>
      api.post<LoginResponse>("/v1/auth/switch-tenant", { tenant_id: tenantId }),
    createTenant: (name: string) => api.post<LoginResponse>("/v1/auth/tenants", { name }),

    // workspaces & sessions
    listWorkspaces: () => api.get<Workspace[]>("/v1/workspaces"),
    createWorkspace: (name: string) =>
      api.post<{ workspace_id: string }>("/v1/workspaces", { name }),
    listSessions: (workspaceId: string) =>
      api.get<Session[]>(`/v1/workspaces/${workspaceId}/sessions`),
    listMessages: (sessionId: string) =>
      api.get<Message[]>(`/v1/sessions/${sessionId}/messages`),

    // runs
    sendMessage: (payload: {
      workspace_id: string;
      session_id?: string;
      content: string;
      agent_id?: string;
    }) => api.post<{ run_id: string; session_id: string }>("/v1/messages", payload),
    getRun: (runId: string) => api.get<Run>(`/v1/runs/${runId}`),
    cancelRun: (runId: string) => api.post<void>(`/v1/runs/${runId}/cancel`),

    // side panels
    usageSummary: () => api.get<Record<string, Usage>>("/v1/usage/summary"),
    budget: () => api.get<BudgetStatus>("/v1/usage/budget"),
    budgetForecast: () => api.get<BudgetForecast>("/v1/usage/budget/forecast"),
    listApprovals: () => api.get<Approval[]>("/v1/approvals"),
    listArtifacts: (query?: { run_id?: string; session_id?: string }) =>
      api.get<Artifact[]>("/v1/artifacts", query),
    artifactDownload: (id: string) =>
      api.get<{ url: string }>(`/v1/artifacts/${id}/download`),
    policy: () => api.get<TenantPolicy>("/v1/policy"),
    listAgents: () => api.get<Agent[]>("/v1/agents"),
    listSkills: () => api.get<Skill[]>("/v1/skills"),
    skillCatalog: () => api.get<Skill[]>("/v1/skills/catalog"),
    billing: () => api.get<BillingOverview>("/v1/billing"),

    // memory
    listMemories: () => api.get<Memory[]>("/v1/memories"),
    createMemory: (m: Partial<Memory>) => api.post<Memory>("/v1/memories", m),
    updateMemory: (id: string, m: Partial<Memory>) =>
      api.patch<Memory>(`/v1/memories/${id}`, m),
    deleteMemory: (id: string) => api.del<void>(`/v1/memories/${id}`),

    // sandboxes (own)
    listSandboxes: () => api.get<Sandbox[]>("/v1/sandboxes"),
    terminateSandbox: (sessionId: string) => api.del<void>(`/v1/sandboxes/${sessionId}`),
  };
}

/** 面向管理员的端点（require_admin / require_role）。 */
export function adminApi(api: ApiClient) {
  return {
    // members
    listMembers: () => api.get<Member[]>("/v1/admin/members"),
    setMemberRole: (memberId: string, role: Role) =>
      api.put<Member>(`/v1/admin/members/${memberId}/role`, { role }),

    // runs & audit
    listRuns: (query?: { status?: string; workspace_id?: string; limit?: number }) =>
      api.get<AdminRun[]>("/v1/admin/runs", query),
    runAudit: (runId: string) => api.get<AuditEvent[]>(`/v1/admin/runs/${runId}/audit`),
    modelRouting: () => api.get<Record<string, unknown>>("/v1/admin/model-routing"),

    // approvals
    decideApproval: (id: string, approve: boolean) =>
      api.post<void>(`/v1/approvals/${id}/decide`, { approve }),

    // policy / agents / skills 写
    updatePolicy: (policy: TenantPolicy) => api.put<TenantPolicy>("/v1/policy", policy),
    createAgent: (a: Partial<Agent>) => api.post<Agent>("/v1/agents", a),
    updateAgent: (id: string, a: Partial<Agent>) => api.put<Agent>(`/v1/agents/${id}`, a),
    createSkill: (s: Partial<Skill>) => api.post<Skill>("/v1/skills", s),
    deleteSkill: (id: string) => api.del<void>(`/v1/skills/${id}`),
    importSkillPreview: (source: string) =>
      api.post<Skill>("/v1/skills/import/preview", { source }),
    importSkill: (source: string) => api.post<Skill>("/v1/skills/import", { source }),

    // risk
    listRules: () => api.get<RiskRule[]>("/v1/risk/rules"),
    createRule: (r: Partial<RiskRule>) => api.post<RiskRule>("/v1/risk/rules", r),
    updateRule: (id: string, r: Partial<RiskRule>) =>
      api.put<RiskRule>(`/v1/risk/rules/${id}`, r),
    deleteRule: (id: string) => api.del<void>(`/v1/risk/rules/${id}`),
    dryRunRule: (expression: string, context: Record<string, unknown>) =>
      api.post<{ matched: boolean; detail?: unknown }>("/v1/risk/rules/dry-run", {
        expression,
        context,
      }),
    // 实测返回 { total, items }，这里解包成数组。
    listIncidents: async () =>
      (await api.get<{ total: number; items: RiskIncident[] }>("/v1/risk/incidents")).items ?? [],
    pauseStatus: () => api.get<PauseStatus>("/v1/risk/pause/status"),
    unpauseTenant: () => api.del<void>("/v1/risk/pause"),
    pauseRun: (runId: string) => api.post<void>(`/v1/risk/runs/${runId}/pause`),
    resumeRun: (runId: string) => api.post<void>(`/v1/risk/runs/${runId}/resume`),

    // platform overview（经营仪表盘）
    platformOverview: (params?: { tenant_id?: string; by_tenant?: number }) =>
      api.get<Record<string, any>>("/v1/platform/overview", params),

    // billing 写
    setSeats: (seats: number) => api.put<BillingOverview>("/v1/billing/seats", { seats }),
    setInterval: (interval: "month" | "year") =>
      api.post<BillingOverview>("/v1/billing/interval", { interval }),
    applyCoupon: (code: string) => api.post<BillingOverview>("/v1/billing/coupon", { code }),
    checkout: () => api.post<{ url: string }>("/v1/billing/checkout"),
    portal: () => api.post<{ url: string }>("/v1/billing/portal"),

    // sandboxes (admin exec)
    listSandboxes: () => api.get<Sandbox[]>("/v1/sandboxes"),
    execSandbox: (sessionId: string, cmd: string) =>
      api.post<{ stdout: string; stderr: string; exit_code: number }>(
        `/v1/sandboxes/${sessionId}/exec`,
        { cmd },
      ),

    // platform agent governance
    platformAgentWorkflows: () =>
      api.get<Array<Record<string, any>>>("/v1/platform/agent/workflows"),
    platformAgentWorkflowRuns: (query?: { tenant_id?: string; limit?: number }) =>
      api.get<Array<Record<string, any>>>("/v1/platform/agent/workflow-runs", query),
    disablePlatformAgentWorkflow: (id: string) =>
      api.post<{ ok: boolean; enabled: boolean }>(`/v1/platform/agent/workflows/${id}/disable`),
    enablePlatformAgentWorkflow: (id: string) =>
      api.post<{ ok: boolean; enabled: boolean }>(`/v1/platform/agent/workflows/${id}/enable`),

    // workflows（agent 编排）
    listWorkflows: () => api.get<WorkflowDef[]>("/v1/workflows"),
    getWorkflow: (id: string) => api.get<WorkflowDef>(`/v1/workflows/${id}`),
    createWorkflow: (w: Partial<WorkflowDef>) =>
      api.post<{ id: string }>("/v1/workflows", w),
    updateWorkflow: (id: string, w: Partial<WorkflowDef>) =>
      api.put<{ ok: boolean }>(`/v1/workflows/${id}`, w),
    deleteWorkflow: (id: string) =>
      api.del<{ ok: boolean }>(`/v1/workflows/${id}`),
    validateWorkflow: (id: string, draft?: Partial<WorkflowDef>) =>
      api.post<{ ok: boolean }>(`/v1/workflows/${id}/validate`, draft),
    triggerWorkflow: (id: string, payload?: Record<string, unknown>) =>
      api.post<{ run_id: string }>(`/v1/workflows/${id}/runs`, {
        payload: payload ?? {},
      }),
    listWorkflowRuns: (query?: {
      workflow_id?: string;
      status?: string;
      limit?: number;
    }) => api.get<WorkflowRun[]>("/v1/workflow-runs", query),
    getWorkflowRun: (runId: string) =>
      api.get<WorkflowRun>(`/v1/workflow-runs/${runId}`),
    cancelWorkflowRun: (runId: string) =>
      api.post<{ ok: boolean }>(`/v1/workflow-runs/${runId}/cancel`),
    resumeWorkflowRun: (runId: string) =>
      api.post<{ ok: boolean }>(`/v1/workflow-runs/${runId}/resume`),

    // MCP servers（agent 通过 MCP 处理业务）
    listMcpServers: () => api.get<McpServerDef[]>("/v1/mcp-servers"),
    createMcpServer: (s: Partial<McpServerDef>) =>
      api.post<{ id: string }>("/v1/mcp-servers", s),
    updateMcpServer: (id: string, s: Partial<McpServerDef>) =>
      api.put<{ ok: boolean }>(`/v1/mcp-servers/${id}`, s),
    deleteMcpServer: (id: string) =>
      api.del<{ ok: boolean }>(`/v1/mcp-servers/${id}`),
    testMcpServer: (id: string) =>
      api.post<{
        ok: boolean;
        tools: { name: string; description: string }[];
      }>(`/v1/mcp-servers/${id}/test`),

    // 商家店铺（Shopify 式多商家入驻审核）
    listAdminShops: (params?: { status?: string; keyword?: string; page?: number; page_size?: number }) =>
      api.get<AdminShopList>("/v1/platform/shops", params),
    updateAdminShop: (tenantId: string, body: Record<string, unknown>) =>
      api.put<{ ok: boolean }>(`/v1/platform/shops/${tenantId}`, body),
    approveShop: (tenantId: string) =>
      api.post<{ ok: boolean; status: string }>(`/v1/platform/shops/${tenantId}/approve`, {}),
    rejectShop: (tenantId: string) =>
      api.post<{ ok: boolean }>(`/v1/platform/shops/${tenantId}/reject`, {}),
    suspendShop: (tenantId: string) =>
      api.post<{ ok: boolean; status: string }>(`/v1/platform/shops/${tenantId}/suspend`, {}),
    resumeShop: (tenantId: string) =>
      api.post<{ ok: boolean; status: string }>(`/v1/platform/shops/${tenantId}/resume`, {}),
    // 商家结算与提现（平台管理端）
    listPayouts: (params?: { status?: string; tenant_id?: string; page?: number; page_size?: number }) =>
      api.get<PayoutList>("/v1/platform/payouts", params),
    settlePayout: (payoutId: string, body: { approve: boolean; admin_note?: string }) =>
      api.post<{ ok: boolean; payout: SellerPayoutRow }>(`/v1/platform/payouts/${payoutId}/settle`, body),
    shopSettlement: (tenantId: string) =>
      api.get<AdminShopSettlement>(`/v1/platform/shops/${tenantId}/settlement`),
    // 平台商城运营（/v1/platform/*，padm）
    platformProducts: () =>
      api.get<{ products: AdminProduct[]; low_stock_threshold: number }>("/v1/platform/products"),
    createPlatformProduct: (body: Partial<AdminProduct>) =>
      api.post<AdminProduct>("/v1/platform/products", body),
    updatePlatformProduct: (id: string, body: Partial<AdminProduct>) =>
      api.put<AdminProduct>(`/v1/platform/products/${id}`, body),
    deletePlatformProduct: (id: string) =>
      api.del<{ ok: boolean }>(`/v1/platform/products/${id}`),
    platformCategories: () =>
      api.get<{ categories: AdminCategory[] }>("/v1/platform/categories"),
    createPlatformCategory: (body: Partial<AdminCategory>) =>
      api.post<AdminCategory>("/v1/platform/categories", body),
    updatePlatformCategory: (id: string, body: Partial<AdminCategory>) =>
      api.put<AdminCategory>(`/v1/platform/categories/${id}`, body),
    deletePlatformCategory: (id: string) =>
      api.del<{ ok: boolean }>(`/v1/platform/categories/${id}`),
    platformOrders: (params?: { status?: string; q?: string }) =>
      api.get<{ orders: AdminOrder[] }>("/v1/platform/orders", params),
    platformCoupons: () =>
      api.get<{ coupons: AdminCoupon[] }>("/v1/platform/coupons"),
    createPlatformCoupon: (body: Partial<AdminCoupon>) =>
      api.post<AdminCoupon>("/v1/platform/coupons", body),
    updatePlatformCoupon: (id: string, body: Partial<AdminCoupon>) =>
      api.put<AdminCoupon>(`/v1/platform/coupons/${id}`, body),
    deletePlatformCoupon: (id: string) =>
      api.del<{ ok: boolean }>(`/v1/platform/coupons/${id}`),
    platformBlogPosts: () =>
      api.get<{ posts: AdminBlogPost[] }>("/v1/platform/shop/blog"),
    createPlatformBlogPost: (body: Partial<AdminBlogPost>) =>
      api.post<AdminBlogPost>("/v1/platform/shop/blog", body),
    updatePlatformBlogPost: (id: string, body: Partial<AdminBlogPost>) =>
      api.put<AdminBlogPost>(`/v1/platform/shop/blog/${id}`, body),
    deletePlatformBlogPost: (id: string) =>
      api.del<{ ok: boolean }>(`/v1/platform/shop/blog/${id}`),
    // 平台内容（banner / 公告 / CMS 落地页）
    platformContent: (params?: { type?: string; active?: boolean }) =>
      api.get<{ items: AdminContent[] }>("/v1/platform/content", params),
    createPlatformContent: (body: Partial<AdminContent>) =>
      api.post<AdminContent>("/v1/platform/content", body),
    updatePlatformContent: (id: string, body: Partial<AdminContent>) =>
      api.put<AdminContent>(`/v1/platform/content/${id}`, body),
    deletePlatformContent: (id: string) =>
      api.del<{ ok: boolean }>(`/v1/platform/content/${id}`),
    // 支付通道（平台管理端配置收单，密钥加密入库）
    listPaymentChannels: () =>
      api.get<PaymentChannelList>("/v1/platform/payment-channels"),
    createPaymentChannel: (body: Record<string, unknown>) =>
      api.post<PaymentChannel>("/v1/platform/payment-channels", body),
    updatePaymentChannel: (provider: string, body: Record<string, unknown>) =>
      api.put<PaymentChannel>(`/v1/platform/payment-channels/${provider}`, body),
    deletePaymentChannel: (provider: string) =>
      api.del<{ ok: boolean }>(`/v1/platform/payment-channels/${provider}`),
    probePaymentChannel: (provider: string) =>
      api.post<PaymentChannel>(`/v1/platform/payment-channels/${provider}/probe`, {}),

    // 标注任务（3B5-2，backend/app/api/routes_annotation.py，padm 鉴权；
    // tenant_id 惯例同 routes_eval：留空即落 PLATFORM 库的跨租户桶，见该
    // 路由模块 docstring，故这里不暴露 tenant_id 参数）。
    listAnnotationTasks: (query?: { status?: string; task_type?: string }) =>
      api.get<{ tasks: AnnotationTask[] }>("/v1/annotation/tasks", query),
    createAnnotationTask: (body: {
      task_type: AnnotationTaskType;
      run_id?: string;
      case_id?: string;
      decision_id?: string;
      instructions?: string;
    }) => api.post<AnnotationTask>("/v1/annotation/tasks", body),
    claimAnnotationTask: (id: string) =>
      api.post<AnnotationTask>(`/v1/annotation/tasks/${id}/claim`, {}),
    submitAnnotationTask: (id: string, payload: Record<string, unknown>) =>
      api.post<AnnotationSubmitResult>(`/v1/annotation/tasks/${id}/submit`, { payload }),
    reclaimExpiredAnnotationTasks: (staleAfterSeconds?: number) =>
      api.post<{ expired: AnnotationTask[]; count: number }>(
        "/v1/annotation/tasks/reclaim-expired",
        staleAfterSeconds !== undefined ? { stale_after_seconds: staleAfterSeconds } : {},
      ),
    // Eval Registry（3B0-4，/v1/eval/*，padm 鉴权，见 routes_eval.py）
    listEvalSuites: (params?: { domain?: string; tenant_id?: string }) =>
      api.get<{ suites: EvalSuite[] }>("/v1/eval/suites", params),
    getEvalSuite: (suiteKey: string, params?: { tenant_id?: string }) =>
      api.get<EvalSuiteDetail>(`/v1/eval/suites/${suiteKey}`, params),
    listEvalRuns: (suiteKey: string, params?: { tenant_id?: string; limit?: number }) =>
      api.get<{ runs: EvalRun[] }>(`/v1/eval/suites/${suiteKey}/runs`, params),
    getEvalRun: (runId: string, params?: { tenant_id?: string }) =>
      api.get<EvalRunDetail>(`/v1/eval/runs/${runId}`, params),
    triggerEvalRun: (
      suiteKey: string,
      body: {
        version?: number;
        trigger?: string;
        run_key?: string;
        include_held_out?: boolean;
        candidate_id?: string;
        change_type?: string;
      },
    ) => api.post<EvalRun>(`/v1/eval/suites/${suiteKey}/runs`, body),
    evalGateStatus: (suiteKey: string, params?: { tenant_id?: string }) =>
      api.get<EvalGateStatus>(`/v1/eval/suites/${suiteKey}/gate`, params),
    evalRegression: (
      suiteKey: string,
      params?: { tenant_id?: string; min_baseline_samples?: number; k?: number },
    ) => api.get<EvalRegressionVerdict>(`/v1/eval/suites/${suiteKey}/regression`, params),
    evalDivergence: (suiteKey: string, params?: { tenant_id?: string }) =>
      api.get<EvalDivergenceReport>(`/v1/eval/suites/${suiteKey}/divergence`, params),

    // RSI operations（3C6-4）：候选批准仍只走后端 gate/audit；模型路由
    // apply 只接收已持久化的 job/candidate 身份，不接收客户端权重。
    rsiPlaybooks: (params?: { tenant_id?: string; limit?: number }) =>
      api.get<{ playbooks: RsiPlaybookVersion[] }>("/v1/rsi/playbooks", params),
    rsiDeployments: (params?: { tenant_id?: string; limit?: number }) =>
      api.get<{ deployments: RsiDeployment[] }>("/v1/rsi/deployments", params),
    rsiJobs: (params?: { tenant_id?: string; limit?: number }) =>
      api.get<{ jobs: OptimizationJob[] }>("/v1/rsi/jobs", params),
    rsiPacing: (params?: { tenant_id?: string; env?: string }) =>
      api.get<RsiPacingQuota>("/v1/rsi/pacing", params),
    rsiModelRoutePolicies: (params?: {
      tenant_id?: string;
      env?: string;
      target?: string;
      active_only?: boolean;
      limit?: number;
    }) => api.get<{ policies: ModelRoutePolicy[] }>("/v1/rsi/model-route-policies", params),
    rsiApplyModelRoutePolicy: (body: {
      tenant_id?: string;
      env: string;
      job_id: string;
      candidate_key: string;
    }) => api.post<ModelRoutePolicy>("/v1/rsi/model-route-policies/apply", body),
    rsiRollbackModelRoutePolicy: (policyId: string, body: {
      tenant_id?: string;
      idempotency_key: string;
      reason: string;
    }) => api.post<ModelRoutePolicy>(
      `/v1/rsi/model-route-policies/${policyId}/rollback`, body),
  };
}

export type UserApi = ReturnType<typeof userApi>;
export type AdminApi = ReturnType<typeof adminApi>;
