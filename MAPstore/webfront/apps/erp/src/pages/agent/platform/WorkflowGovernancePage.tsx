import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, EmptyState, Spinner, useAuth } from "@shop/shared";
import { useState } from "react";

export function WorkflowGovernancePage() {
  const { admin } = useAuth();
  const qc = useQueryClient();
  const [err, setErr] = useState("");

  const workflows = useQuery({
    queryKey: ["platform-agent-workflows"],
    queryFn: () => admin.platformAgentWorkflows(),
  });

  const runs = useQuery({
    queryKey: ["platform-agent-workflow-runs"],
    queryFn: () => admin.platformAgentWorkflowRuns({ limit: 200 }),
  });

  const invalidate = () => {
    qc.invalidateQueries({ queryKey: ["platform-agent-workflows"] });
    qc.invalidateQueries({ queryKey: ["platform-agent-workflow-runs"] });
  };

  const disable = useMutation({
    mutationFn: (id: string) => admin.disablePlatformAgentWorkflow(id),
    onSuccess: () => { setErr(""); invalidate(); },
    onError: (e) => setErr(e instanceof ApiClientError ? e.message : "停用失败"),
  });

  const enable = useMutation({
    mutationFn: (id: string) => admin.enablePlatformAgentWorkflow(id),
    onSuccess: () => { setErr(""); invalidate(); },
    onError: (e) => setErr(e instanceof ApiClientError ? e.message : "启用失败"),
  });

  return (
    <div className="mx-auto max-w-6xl overflow-y-auto p-6">
      <h2 className="mb-4 text-lg font-semibold">Agent 编排治理</h2>
      <p className="mb-4 text-sm text-dim">
        平台控制面：跨租户查看 Agent workflow，停用或恢复商户编排。
      </p>
      {err && <p className="mb-3 text-sm text-err">{err}</p>}

      <h3 className="mb-2 text-sm font-semibold">Workflow 列表</h3>
      {workflows.isLoading ? (
        <Spinner />
      ) : workflows.data?.length ? (
        <div className="overflow-hidden rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead className="bg-panel text-dim">
              <tr>
                <th className="px-4 py-3 text-left">名称</th>
                <th className="px-4 py-3 text-left">租户</th>
                <th className="px-4 py-3 text-left">状态</th>
                <th className="px-4 py-3 text-right">操作</th>
              </tr>
            </thead>
            <tbody>
              {workflows.data.map((w: any) => (
                <tr key={w.id} className="border-t border-border">
                  <td className="px-4 py-3 font-medium">{w.name}</td>
                  <td className="px-4 py-3 text-dim">{w.tenant_id}</td>
                  <td className="px-4 py-3">
                    <span className={w.enabled ? "text-ok" : "text-dim"}>
                      {w.enabled ? "已启用" : "已停用"}
                    </span>
                  </td>
                  <td className="px-4 py-3 text-right">
                    {w.enabled ? (
                      <Button variant="ghost" onClick={() => disable.mutate(w.id)} disabled={disable.isPending}>停用</Button>
                    ) : (
                      <Button variant="ghost" onClick={() => enable.mutate(w.id)} disabled={enable.isPending}>启用</Button>
                    )}
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <EmptyState title="暂无 workflow" hint="商户尚未创建编排。" />
      )}

      <h3 className="mb-2 mt-6 text-sm font-semibold">运行记录</h3>
      {runs.isLoading ? (
        <Spinner />
      ) : runs.data?.length ? (
        <div className="overflow-hidden rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead className="bg-panel text-dim">
              <tr>
                <th className="px-4 py-3 text-left">运行</th>
                <th className="px-4 py-3 text-left">租户</th>
                <th className="px-4 py-3 text-left">状态</th>
                <th className="px-4 py-3 text-left">开始时间</th>
              </tr>
            </thead>
            <tbody>
              {runs.data.map((r: any) => (
                <tr key={r.id} className="border-t border-border">
                  <td className="px-4 py-3 font-mono text-xs">{r.id}</td>
                  <td className="px-4 py-3 text-dim">{r.tenant_id}</td>
                  <td className="px-4 py-3">{r.status}</td>
                  <td className="px-4 py-3 text-dim">{r.started_at || r.created_at || "—"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <EmptyState title="暂无运行记录" hint="商户尚未运行 workflow。" />
      )}
    </div>
  );
}
