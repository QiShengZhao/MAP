import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Button, Spinner, useAuth } from "@thor/shared";
import { QueryError } from "../components/QueryError";

interface RunRecord { id: string; tenant_id: string; status: string; usage: unknown; error: string | null; created_at: string }
interface IncidentRecord { id: string; tenant_id: string; rule_name: string; severity: string; action: string; action_executed: boolean; created_at: string }

export function AuditPage() {
  const { api } = useAuth();
  const [tenantId, setTenantId] = useState("");
  const runs = useQuery({
    queryKey: ["platform-runs", tenantId],
    queryFn: () => api.get<RunRecord[]>("/v1/platform/runs", { tenant_id: tenantId || undefined, limit: 100 }),
  });
  const incidents = useQuery({
    queryKey: ["platform-incidents", tenantId],
    queryFn: () => api.get<IncidentRecord[]>("/v1/platform/incidents", { tenant_id: tenantId || undefined, limit: 100 }),
  });
  return <div className="mx-auto max-w-6xl space-y-4 p-6">
    <header className="flex items-center justify-between gap-4"><div><h2 className="text-lg font-semibold">Thor 运行与风控记录</h2>
      <p className="mt-1 text-sm text-dim">跨租户最近 100 条记录。此处不是 Commerce 业务变更审计，也不包含平台管理操作的完整变更日志。</p></div>
      <label className="text-xs text-dim">租户 ID<input value={tenantId} onChange={event => setTenantId(event.target.value)} className="ml-2 w-40 rounded-md border border-border bg-bg px-2 py-1" /></label>
      <Button variant="ghost" disabled={runs.isFetching || incidents.isFetching} onClick={() => { void runs.refetch(); void incidents.refetch(); }}>刷新</Button>
    </header>
    <section className="rounded-lg border border-border p-4" aria-label="运行记录"><h3 className="mb-3 font-semibold">运行记录</h3>
      {runs.isLoading ? <Spinner /> : runs.isError ? <QueryError error={runs.error} onRetry={() => runs.refetch()} label="运行记录加载失败" />
        : <div className="overflow-x-auto"><table className="w-full text-left text-sm"><thead><tr>{["时间", "运行 / 租户", "状态", "用量 / 错误"].map(label => <th key={label} className="px-3 py-2">{label}</th>)}</tr></thead>
          <tbody>{runs.data?.map(run => <tr key={run.id} className="border-t border-border"><td className="px-3 py-3">{new Date(run.created_at).toLocaleString()}</td><td className="px-3 py-3"><p>{run.id}</p><p className="text-xs text-dim">{run.tenant_id}</p></td><td className="px-3 py-3">{run.status}</td><td className="px-3 py-3"><pre className="whitespace-pre-wrap text-xs">{JSON.stringify(run.usage, null, 2)}</pre>{run.error && <p className="text-err">{run.error}</p>}</td></tr>)}
            {runs.data?.length === 0 && <tr><td colSpan={4} className="px-3 py-6 text-center text-dim">暂无运行记录</td></tr>}</tbody>
        </table></div>}
    </section>
    <section className="rounded-lg border border-border p-4" aria-label="风控事件"><h3 className="mb-3 font-semibold">风控事件</h3>
      {incidents.isLoading ? <Spinner /> : incidents.isError ? <QueryError error={incidents.error} onRetry={() => incidents.refetch()} label="风控事件加载失败" />
        : <ul className="divide-y divide-border">{incidents.data?.map(incident => <li key={incident.id} className="py-3 text-sm">
          <p>{new Date(incident.created_at).toLocaleString()} · {incident.rule_name} · {incident.severity}</p>
          <p className="mt-1 text-xs text-dim">{incident.tenant_id} · {incident.action} · {incident.action_executed ? "已执行" : "未执行"}</p>
        </li>)}{incidents.data?.length === 0 && <li className="py-6 text-center text-sm text-dim">暂无风控事件</li>}</ul>}
    </section>
  </div>;
}
