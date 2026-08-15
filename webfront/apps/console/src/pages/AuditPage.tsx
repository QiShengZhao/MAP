import { useQuery } from "@tanstack/react-query";
import { ApiClientError, Spinner, useAuth } from "@map/shared";

interface AuditRow {
  id: string;
  tenant_id: string;
  actor_id: string;
  actor_kind: "user" | "agent";
  action: string;
  entity_type: string;
  entity_id: string;
  before_json: Record<string, unknown>;
  after_json: Record<string, unknown>;
  created_at: string;
}

export function AuditPage() {
  const { api } = useAuth();
  const { data, isLoading, error, refetch } = useQuery({
    queryKey: ["platform-audit"],
    queryFn: () => api.get<AuditRow[]>("/v1/platform/audit"),
  });
  const rows = data ?? [];
  return (
    <div className="mx-auto max-w-6xl space-y-4 p-6">
      <div className="flex items-center justify-between">
        <h2 className="text-lg font-semibold">平台审计</h2>
        <button className="text-sm text-accent" onClick={() => refetch()}>刷新</button>
      </div>
      {error instanceof ApiClientError && <p className="text-sm text-err">{error.message}</p>}
      {isLoading ? (
        <div className="flex justify-center py-12"><Spinner /></div>
      ) : (
        <div className="overflow-hidden rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead className="bg-panel text-dim">
              <tr>
                <th className="px-4 py-3 text-left">时间</th>
                <th className="px-4 py-3 text-left">操作者</th>
                <th className="px-4 py-3 text-left">类型</th>
                <th className="px-4 py-3 text-left">动作</th>
                <th className="px-4 py-3 text-left">对象</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((r) => (
                <tr key={r.id} className="border-t border-border align-top">
                  <td className="px-4 py-3 text-dim">
                    {new Date(r.created_at).toLocaleString()}
                  </td>
                  <td className="px-4 py-3">
                    <span className={r.actor_kind === "agent" ? "text-accent" : "text-text"}>
                      {r.actor_kind === "agent" ? "🤖 agent" : "👤 user"}
                    </span>
                    <span className="block text-xs text-dim">{r.actor_id}</span>
                  </td>
                  <td className="px-4 py-3">{r.entity_type || "—"}</td>
                  <td className="px-4 py-3 font-medium">{r.action}</td>
                  <td className="px-4 py-3">
                    <span className="block">{r.entity_id}</span>
                    <span className="block text-xs text-dim">{r.tenant_id}</span>
                  </td>
                </tr>
              ))}
              {rows.length === 0 && (
                <tr><td colSpan={5} className="px-4 py-10 text-center text-dim">暂无审计记录</td></tr>
              )}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
