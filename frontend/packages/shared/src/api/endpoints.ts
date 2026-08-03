import type { ApiClient } from "./client";
import type {
  AdminRun,
  Agent,
  Approval,
  Artifact,
  AuditEvent,
  BillingOverview,
  BudgetForecast,
  BudgetStatus,
  LoginResponse,
  Member,
  Memory,
  Message,
  PauseStatus,
  RiskIncident,
  RiskRule,
  Role,
  Run,
  Sandbox,
  Session,
  Skill,
  TenantPolicy,
  Usage,
  Workspace,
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
  };
}

export type UserApi = ReturnType<typeof userApi>;
export type AdminApi = ReturnType<typeof adminApi>;
