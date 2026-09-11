import { Fragment, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { ApiClientError, Spinner, useAuth } from "@thor/shared";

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

function diffLines(before: Record<string, unknown>, after: Record<string, unknown>) {
  const keys = new Set([...Object.keys(before), ...Object.keys(after)]);
  return Array.from(keys).sort().map((key) => {
    const b = JSON.stringify(before[key]);
    const a = JSON.stringify(after[key]);
    if (b === a) return { key, text: `${key}: ${b}`, tone: "" };
    if (!(key in before)) return { key, text: `+ ${key}: ${a}`, tone: "text-ok" };
    if (!(key in after)) return { key, text: `- ${key}: ${b}`, tone: "text-err" };
    return { key, text: `~ ${key}: ${b} → ${a}`, tone: "text-accent" };
  });
}

export function AuditPage() {
  const { api } = useAuth();
  const [actorKind, setActorKind] = useState("");
  const [tenantId, setTenantId] = useState("");
  const [expanded, setExpanded] = useState<string | null>(null);
  const { data, isLoading, error, refetch } = useQuery({
    queryKey: ["platform-audit", actorKind, tenantId],
    queryFn: () => api.get<AuditRow[]>("/v1/platform/audit", {
      actor_kind: actorKind || undefined,
      tenant_id: tenantId || undefined,
    }),
  });
  const rows = data ?? [];
  return (
    <div className="mx-auto max-w-6xl space-y-4 p-6">
      <div className="flex items-center justify-between">
        <h2 className="text-lg font-semibold">平台审计</h2>
        <div className="flex items-center gap-2">
          <input
            value={tenantId}
            onChange={(e) => setTenantId(e.target.value)}
            placeholder="租户 ID"
            className="w-40 rounded-md border border-border bg-bg px-2 py-1 text-xs outline-none focus:border-accent"
          />
          <select
            value={actorKind}
            onChange={(e) => setActorKind(e.target.value)}
            className="rounded-md border border-border bg-bg px-2 py-1 text-xs outline-none focus:border-accent"
          >
            <option value="">全部操作者</option>
            <option value="user">人类用户</option>
            <option value="agent">Agent</option>
          </select>
          <button className="text-sm text-accent" onClick={() => refetch()}>刷新</button>
        </div>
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
                <Fragment key={r.id}>
                  <tr className="border-t border-border align-top cursor-pointer hover:bg-surface"
                    onClick={() => setExpanded(expanded === r.id ? null : r.id)}>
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
                  {expanded === r.id && (
                    <tr className="border-t border-border bg-panel/40">
                      <td colSpan={5} className="px-4 py-3">
                        <div className="grid gap-3 md:grid-cols-2">
                          <div className="max-h-64 overflow-auto rounded-lg bg-bg p-3 text-xs leading-5">
                            {diffLines(r.before_json, r.after_json).map((line) => (
                              <div key={line.key} className={`break-all ${line.tone}`}>{line.text}</div>
                            ))}
                          </div>
                        </div>
                      </td>
                    </tr>
                  )}
                </Fragment>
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
