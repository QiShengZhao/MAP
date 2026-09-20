import type { ApiClient, McpServerDef, WorkflowDef, WorkflowRun } from "@shop/shared";
import type {
  AgentAction,
  AgentApproval,
  AgentMemory,
  AgentMetric,
  AgentRun,
  ErpOpsHealth,
  SourceAdapter,
  SourceSnapshot,
  SupplierOffer,
  SupplierOfferPrice,
} from "./api";

/**
 * Optional automation-extension client.
 *
 * The commerce ERP does not import this module. Keeping these endpoints in a
 * separate module prevents the production commerce bundle from acquiring a
 * runtime dependency on the independently deployed automation application.
 */
export function agentApi(api: ApiClient) {
  const q = (value?: Record<string, string | number | boolean | undefined>) => value;
  return {
    agentSourceImport: (body: Record<string, unknown>) => api.post<{ run_id: string; status: string; product_id: string; warnings: string[] }>("/v1/erp/agent/source-import", body),
    agentSourceImportQueue: (body: Record<string, unknown>) => api.post<{ run_id: string; status: string }>("/v1/erp/agent/source-import/queue", body),
    agentSourceAdapters: () => api.get<{ adapters: SourceAdapter[] }>("/v1/erp/agent/source-adapters"),
    agentRuns: (status?: string) => api.get<{ total: number; runs: AgentRun[] }>("/v1/erp/agent/runs", q(status ? { status } : undefined)),
    agentRun: (id: string) => api.get<{ run: AgentRun; actions: AgentAction[]; approvals: AgentApproval[] }>(`/v1/erp/agent/runs/${id}`),
    agentMetrics: () => api.get<{ metrics: AgentMetric[] }>("/v1/erp/agent/metrics"),
    agentMemories: (scope?: string) => api.get<{ memories: AgentMemory[] }>("/v1/erp/agent/memories", q(scope ? { scope_key: scope } : undefined)),
    sourceOffers: (params?: { product_id?: string; source_channel?: string }) => api.get<{ offers: SupplierOffer[] }>("/v1/erp/agent/source-offers", q(params)),
    sourceOfferPriceHistory: (id: string) => api.get<{ offer_id: string; history: SupplierOfferPrice[] }>(`/v1/erp/agent/source-offers/${id}/price-history`),
    sourceSnapshots: (sourceChannel?: string) => api.get<{ snapshots: SourceSnapshot[] }>("/v1/erp/agent/source-snapshots", q(sourceChannel ? { source_channel: sourceChannel } : undefined)),
    sourceSnapshotDiff: (id: string) => api.get<{ snapshot_id: string; previous_id: string | null; changes: Record<string, { before: unknown; after: unknown }> }>(`/v1/erp/agent/source-snapshots/${id}/diff`),
    approveAgentRun: (id: string) => api.post<AgentRun>(`/v1/erp/agent/runs/${id}/approve`, {}),
    rejectAgentRun: (id: string, reason: string) => api.post<AgentRun>(`/v1/erp/agent/runs/${id}/reject`, {}, q({ reason })),
    agentWorkflows: () => api.get<WorkflowDef[]>("/v1/erp/agent/workflows"),
    agentWorkflow: (id: string) => api.get<WorkflowDef>(`/v1/erp/agent/workflows/${id}`),
    createAgentWorkflow: (workflow: Partial<WorkflowDef>) => api.post<{ id: string }>("/v1/erp/agent/workflows", workflow),
    updateAgentWorkflow: (id: string, workflow: Partial<WorkflowDef>) => api.put<{ ok: boolean }>(`/v1/erp/agent/workflows/${id}`, workflow),
    deleteAgentWorkflow: (id: string) => api.del<{ ok: boolean }>(`/v1/erp/agent/workflows/${id}`),
    validateAgentWorkflow: (id: string, draft?: Partial<WorkflowDef>) => api.post<{ ok: boolean }>(`/v1/erp/agent/workflows/${id}/validate`, draft),
    triggerAgentWorkflow: (id: string, payload?: Record<string, unknown>) => api.post<{ run_id: string }>(`/v1/erp/agent/workflows/${id}/runs`, { payload: payload ?? {} }),
    agentWorkflowRuns: (query?: { workflow_id?: string; status?: string; limit?: number }) => api.get<WorkflowRun[]>("/v1/erp/agent/workflow-runs", query),
    agentWorkflowRun: (runId: string) => api.get<WorkflowRun>(`/v1/erp/agent/workflow-runs/${runId}`),
    cancelAgentWorkflowRun: (runId: string) => api.post<{ ok: boolean }>(`/v1/erp/agent/workflow-runs/${runId}/cancel`),
    resumeAgentWorkflowRun: (runId: string) => api.post<{ ok: boolean }>(`/v1/erp/agent/workflow-runs/${runId}/resume`),
    agentMcpServers: () => api.get<McpServerDef[]>("/v1/mcp-servers"),
    opsHealth: () => api.get<ErpOpsHealth>("/v1/erp/ops/health"),
  };
}
