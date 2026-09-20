import { useQuery } from "@tanstack/react-query";
import { Spinner, useAuth } from "@shop/shared";
import { Card } from "../../components/ui";
import { Link } from "react-router-dom";
import { agentApi } from "../../agentApi";
import { Badge, statusTone } from "../../components/ui";

export function AgentOverviewTab() {
  const { api } = useAuth();
  const agent = useQuery({ queryKey: ["erp", "agent-runs", ""], queryFn: () => agentApi(api).agentRuns() });
  const workflows = useQuery({ queryKey: ["erp", "agent-workflow-runs-overview"], queryFn: () => agentApi(api).agentWorkflowRuns({ limit: 50 }) });
  const health = useQuery({ queryKey: ["erp", "ops-health"], queryFn: () => agentApi(api).opsHealth() });

  const runs = agent.data?.runs ?? [];
  const wfRuns = workflows.data ?? [];
  const pending = runs.filter((r) => r.status === "awaiting_approval").length;
  const failed = runs.filter((r) => r.status === "failed").length + wfRuns.filter((r) => r.status === "failed").length;
  const recent = [...runs, ...wfRuns.map((r) => ({ id: r.id, agent_type: "workflow", status: r.status, intent: r.workflow_name || r.workflow_id, plan: {}, output: {}, error: r.error, duration_ms: 0, planner_used: false, fallback_used: false, planner_meta: {}, created_at: r.created_at, completed_at: r.finished_at || null }))]
    .sort((a, b) => (b.created_at || "").localeCompare(a.created_at || ""))
    .slice(0, 8);

  return (
    <div className="space-y-4">
      <div className="grid gap-3 md:grid-cols-4">
        <Card><p className="text-xs text-dim">待审批</p><p className="mt-1 text-2xl font-semibold">{pending}</p></Card>
        <Card><p className="text-xs text-dim">失败任务</p><p className="mt-1 text-2xl font-semibold text-err">{failed}</p></Card>
        <Card><p className="text-xs text-dim">Agent 运行</p><p className="mt-1 text-2xl font-semibold">{runs.length}</p></Card>
        <Card><p className="text-xs text-dim">Workflow 运行</p><p className="mt-1 text-2xl font-semibold">{wfRuns.length}</p></Card>
      </div>

      <Card title="运行健康" desc="Outbox、审批、采购与物流状态">
        <div className="flex flex-wrap gap-3 text-sm">
          <Badge tone={health.data?.status === "critical" ? "err" : health.data?.status === "warn" ? "warn" : "accent"}>{health.data?.status ?? "loading"}</Badge>
          <span className="text-dim">失败 Outbox {health.data?.checks.outbox_failed ?? 0}</span>
          <span className="text-dim">待审批 {health.data?.checks.pending_approvals ?? 0}</span>
          <span className="text-dim">逾期采购 {health.data?.checks.overdue_purchase_orders ?? 0}</span>
          <span className="text-dim">阻塞跟进 {health.data?.checks.follow_ups_awaiting_connector ?? 0}</span>
        </div>
      </Card>

      <Card title="快捷入口" desc="从业务页继续操作，结果统一回到任务中心">
        <div className="grid gap-2 md:grid-cols-3">
          <Link className="rounded-lg border border-border p-3 text-sm hover:bg-surface" to="/agent?tab=source">供应源选品</Link>
          <Link className="rounded-lg border border-border p-3 text-sm hover:bg-surface" to="/agent?tab=tasks">任务与审批</Link>
          <Link className="rounded-lg border border-border p-3 text-sm hover:bg-surface" to="/agent?tab=quick">内容生成 / CRM</Link>
          <Link className="rounded-lg border border-border p-3 text-sm hover:bg-surface" to="/agent?tab=memory">记忆 / Workflow</Link>
        </div>
      </Card>

      <Card title="最近任务" desc="Agent 与 Workflow 最近运行">
        {agent.isLoading || workflows.isLoading ? <Spinner /> : recent.length ? (
          <div className="space-y-2">
            {recent.map((r) => (
              <div key={r.id} className="flex items-center gap-3 rounded-lg border border-border px-3 py-2 text-sm">
                <Badge tone={statusTone(r.status)}>{r.status}</Badge>
                <span className="min-w-0 flex-1 truncate">{r.intent || r.id}</span>
                <span className="text-xs text-dim">{r.created_at}</span>
              </div>
            ))}
          </div>
        ) : <p className="text-sm text-dim">暂无任务</p>}
      </Card>
    </div>
  );
}
