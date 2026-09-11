import { useQuery } from "@tanstack/react-query";
import { useAuth } from "@shop/shared";
import { Card } from "../../components/ui";
import { Link } from "react-router-dom";
import type { AgentMemory } from "../../api";
import { agentApi } from "../../agentApi";

export function AgentMemoryTab() {
  const { api } = useAuth();
  const memories = useQuery({ queryKey: ["erp", "agent-memories"], queryFn: () => agentApi(api).agentMemories() });

  return (
    <div className="space-y-4">
      <Card title="Agent 记忆" desc="按供应源沉淀的历史成本、交期和风险观察">
        <div className="grid gap-2 md:grid-cols-2">
          {(memories.data?.memories ?? []).slice(0, 20).map((m: AgentMemory) => (
            <div key={m.id} className="rounded-lg bg-surface p-3 text-xs">
              <div className="mb-1 flex items-center justify-between"><b>{m.scope_key}</b><span className="text-dim">{m.created_at}</span></div>
              <p className="text-dim">{String(m.content.supplier_cost_cents ?? "成本未知")} 分 · MOQ {String(m.content.moq ?? "—")} · 交期 {String(m.content.lead_time_days ?? "—")} 天</p>
            </div>
          ))}
          {(memories.data?.memories ?? []).length === 0 && <span className="text-sm text-dim">暂无 Agent 记忆</span>}
        </div>
      </Card>

      <Card title="Workflow" desc="管理 Agent 编排与运行记录">
        <div className="grid gap-3 md:grid-cols-2">
          <Link className="rounded-lg border border-border p-4 hover:bg-surface" to="/agent/workflows">编排列表</Link>
          <Link className="rounded-lg border border-border p-4 hover:bg-surface" to="/agent/workflow-runs">运行记录</Link>
        </div>
      </Card>
    </div>
  );
}
