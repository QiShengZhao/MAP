import { useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, Spinner, useAuth } from "@shop/shared";
import { Card } from "../../components/ui";
import type { AgentRun } from "../../api";
import { agentApi } from "../../agentApi";
import { Badge, Table, inputCls, statusTone, useToast } from "../../components/ui";

export function AgentTasksTab() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [statusFilter, setStatusFilter] = useState("");
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);

  const agentRuns = useQuery({
    queryKey: ["erp", "agent-runs", statusFilter],
    queryFn: () => agentApi(api).agentRuns(statusFilter || undefined),
  });
  const workflowRuns = useQuery({
    queryKey: ["erp", "agent-workflow-runs", statusFilter],
    queryFn: () => agentApi(api).agentWorkflowRuns({ limit: 100 }),
  });
  const selectedRun = useQuery({
    queryKey: ["erp", "agent-run", selectedRunId],
    queryFn: () => agentApi(api).agentRun(selectedRunId!),
    enabled: !!selectedRunId,
  });

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ["erp", "agent-runs"] });
    qc.invalidateQueries({ queryKey: ["erp", "agent-workflow-runs"] });
    qc.invalidateQueries({ queryKey: ["erp", "agent-run"] });
  };

  const approve = useMutation({
    mutationFn: (id: string) => agentApi(api).approveAgentRun(id),
    onSuccess: () => { invalidate(); toast.ok("已审批并发布到自有 Shop"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "审批失败"),
  });

  const reject = useMutation({
    mutationFn: (id: string) => agentApi(api).rejectAgentRun(id, window.prompt("拒绝原因", "") ?? ""),
    onSuccess: () => { invalidate(); toast.ok("Agent 动作已拒绝"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "拒绝失败"),
  });

  const runs = agentRuns.data?.runs ?? [];
  const wfRuns = workflowRuns.data ?? [];

  return (
    <div className="space-y-4">
      <Card title="Agent 任务" desc="高风险动作必须人工审批">
        <div className="mb-3 flex items-center gap-2">
          <select className={inputCls} value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
            <option value="">全部状态</option>
            <option value="awaiting_approval">待审批</option>
            <option value="completed">已完成</option>
            <option value="failed">失败</option>
            <option value="rejected">已拒绝</option>
          </select>
          <span className="text-xs text-dim">共 {agentRuns.data?.total ?? 0} 次运行</span>
        </div>
        <Table<AgentRun>
          rowKey={(r) => r.id}
          cols={[
            { key: "type", label: "Agent", render: (r) => r.agent_type },
            { key: "status", label: "状态", render: (r) => <Badge tone={statusTone(r.status)}>{r.status}</Badge> },
            { key: "result", label: "建议", render: (r) => <span className={r.output?.risk === "high" ? "text-err" : "text-dim"}>{String(r.output?.recommendation ?? r.output?.product_id ?? r.error ?? "—")}</span> },
            { key: "op", label: "操作", render: (r) => <div className="flex gap-1"><Button variant="ghost" onClick={() => setSelectedRunId(r.id)}>详情</Button>{r.status === "awaiting_approval" && <><Button variant="ghost" onClick={() => approve.mutate(r.id)}>{r.agent_type.includes("fulfillment") ? "批准恢复方案" : r.agent_type.includes("replenishment") ? "审批补货" : "审批并发布"}</Button><Button variant="ghost" onClick={() => reject.mutate(r.id)}>拒绝</Button></>}</div> },
            { key: "created", label: "时间", render: (r) => r.created_at },
          ]}
          rows={runs}
          loading={agentRuns.isLoading}
          empty="暂无 Agent 任务"
        />
        {selectedRun.data?.run && <div className="mt-4 rounded-lg bg-surface p-4 text-sm">
          <div className="mb-3 flex items-center justify-between"><b>{selectedRun.data.run.intent}</b><Button variant="ghost" onClick={() => setSelectedRunId(null)}>关闭</Button></div>
          <div className="grid gap-3 md:grid-cols-3">
            <div><p className="text-xs text-dim">执行计划</p><pre className="mt-1 max-h-28 overflow-auto whitespace-pre-wrap text-xs">{JSON.stringify(selectedRun.data.run.plan, null, 2)}</pre></div>
            <div><p className="text-xs text-dim">输出</p><pre className="mt-1 max-h-28 overflow-auto whitespace-pre-wrap text-xs">{JSON.stringify(selectedRun.data.run.output, null, 2)}</pre></div>
            <div><p className="text-xs text-dim">工具动作</p><div className="mt-1 space-y-1">{selectedRun.data.actions.map((a) => <div key={a.id} className="flex items-center justify-between text-xs"><span>{a.tool}</span><Badge tone={statusTone(a.status)}>{a.status}</Badge></div>)}</div></div>
          </div>
        </div>}
      </Card>

      <Card title="Workflow 任务" desc="编排运行记录与失败恢复">
        {workflowRuns.isLoading ? <Spinner /> : wfRuns.length ? (
          <Table<any>
            rowKey={(r) => r.id}
            cols={[
              { key: "name", label: "编排", render: (r) => r.workflow_name || r.workflow_id },
              { key: "status", label: "状态", render: (r) => <Badge tone={statusTone(r.status)}>{r.status}</Badge> },
              { key: "error", label: "错误", render: (r) => r.error || "—" },
              { key: "created", label: "时间", render: (r) => r.created_at },
              { key: "op", label: "操作", render: (r) => <Link className="text-accent hover:underline" to={`/agent/workflow-runs/${r.id}`}>详情</Link> },
            ]}
            rows={wfRuns}
            empty="暂无 Workflow 运行"
          />
        ) : <p className="text-sm text-dim">暂无 Workflow 运行</p>}
      </Card>
    </div>
  );
}
