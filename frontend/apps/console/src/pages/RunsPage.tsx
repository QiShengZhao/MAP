import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ApiClientError,
  Button,
  Card,
  EmptyState,
  Spinner,
  StatusBadge,
  useAuth,
  type RunStatus,
} from "@map/shared";

const STATUS_OPTIONS: Array<{ value: string; label: string }> = [
  { value: "all", label: "全部" },
  { value: "queued", label: "排队中" },
  { value: "running", label: "运行中" },
  { value: "awaiting_approval", label: "待审批" },
  { value: "paused", label: "已暂停" },
  { value: "completed", label: "已完成" },
  { value: "failed", label: "失败" },
  { value: "cancelled", label: "已取消" },
];

function AuditPanel({ runId, onClose }: { runId: string; onClose: () => void }) {
  const { admin } = useAuth();
  const { data, isLoading } = useQuery({
    queryKey: ["run-audit", runId],
    queryFn: () => admin.runAudit(runId),
  });

  return (
    <Card className="mt-4">
      <div className="mb-3 flex items-center justify-between">
        <h3 className="text-sm font-semibold">
          运行审计 · <span className="font-mono text-xs text-dim">{runId.slice(0, 8)}</span>
        </h3>
        <button onClick={onClose} className="text-dim hover:text-text" title="关闭">
          ✕
        </button>
      </div>
      {isLoading ? (
        <Spinner />
      ) : data?.length ? (
        <ol className="space-y-2">
          {data.map((ev) => (
            <li key={ev.seq} className="rounded-md border border-border bg-bg p-2">
              <div className="flex items-center gap-2 text-xs">
                <span className="font-mono text-dim">#{ev.seq}</span>
                <span className="text-accent">{ev.type}</span>
                {ev.created_at && <span className="text-dim">{ev.created_at}</span>}
              </div>
              <details className="mt-1">
                <summary className="cursor-pointer text-xs text-dim">payload</summary>
                <pre className="mt-1 overflow-x-auto whitespace-pre-wrap break-words text-xs text-text">
                  {JSON.stringify(ev.payload, null, 2)}
                </pre>
              </details>
            </li>
          ))}
        </ol>
      ) : (
        <p className="text-sm text-dim">暂无审计事件。</p>
      )}
    </Card>
  );
}

export function RunsPage() {
  const { admin, user } = useAuth();
  const qc = useQueryClient();
  const [status, setStatus] = useState("all");
  const [selected, setSelected] = useState<string | null>(null);
  const [err, setErr] = useState("");

  const query = status === "all" ? undefined : { status };
  const { data, isLoading } = useQuery({
    queryKey: ["admin-runs", { status }],
    queryFn: () => admin.listRuns(query),
  });

  function invalidate() {
    qc.invalidateQueries({ queryKey: ["admin-runs"] });
  }

  const wrap =
    <T,>(fn: (id: T) => Promise<unknown>) =>
    async (id: T) => {
      setErr("");
      try {
        await fn(id);
        invalidate();
      } catch (e) {
        setErr(e instanceof ApiClientError ? e.message : "操作失败");
      }
    };

  const pauseRun = useMutation({ mutationFn: wrap((id: string) => admin.pauseRun(id)) });
  const resumeRun = useMutation({ mutationFn: wrap((id: string) => admin.resumeRun(id)) });
  const cancelRun = useMutation({ mutationFn: wrap((id: string) => user.cancelRun(id)) });

  const canPause = (s: RunStatus) => s === "running" || s === "queued";
  const canResume = (s: RunStatus) => s === "paused";
  const canCancel = (s: RunStatus) =>
    s === "running" || s === "queued" || s === "paused" || s === "awaiting_approval";

  return (
    <div className="mx-auto max-w-5xl overflow-y-auto p-6">
      <div className="mb-4 flex items-center gap-3">
        <h2 className="text-lg font-semibold">运行</h2>
        <div className="flex-1" />
        <label className="flex items-center gap-2 text-xs text-dim">
          状态
          <select
            value={status}
            onChange={(e) => setStatus(e.target.value)}
            className="rounded-md border border-border bg-panel px-2 py-1 text-sm text-text outline-none focus:border-accent"
          >
            {STATUS_OPTIONS.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </select>
        </label>
      </div>

      {err && <p className="mb-3 text-sm text-err">{err}</p>}

      {isLoading ? (
        <div className="flex justify-center py-10">
          <Spinner />
        </div>
      ) : data?.length ? (
        <div className="overflow-hidden rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead className="bg-panel text-dim">
              <tr>
                <th className="px-3 py-2 text-left font-normal">运行 ID</th>
                <th className="px-3 py-2 text-left font-normal">状态</th>
                <th className="px-3 py-2 text-left font-normal">会话</th>
                <th className="px-3 py-2 text-right font-normal">成本</th>
                <th className="px-3 py-2 text-left font-normal">创建时间</th>
                <th className="px-3 py-2 text-right font-normal">操作</th>
              </tr>
            </thead>
            <tbody>
              {data.map((r) => (
                <tr
                  key={r.id}
                  onClick={() => setSelected(r.id)}
                  className={`cursor-pointer border-t border-border hover:bg-surface ${
                    selected === r.id ? "bg-surface" : ""
                  }`}
                >
                  <td className="px-3 py-2 font-mono text-xs">{r.id.slice(0, 8)}</td>
                  <td className="px-3 py-2">
                    <StatusBadge status={r.status} />
                  </td>
                  <td className="px-3 py-2 font-mono text-xs text-dim">{r.session_id?.slice(0, 8) ?? "—"}</td>
                  <td className="px-3 py-2 text-right">${(r.usage?.cost_usd ?? 0).toFixed(4)}</td>
                  <td className="px-3 py-2 text-dim">{r.created_at ?? "—"}</td>
                  <td className="px-3 py-2" onClick={(e) => e.stopPropagation()}>
                    <div className="flex justify-end gap-1">
                      {canPause(r.status) && (
                        <Button
                          variant="ghost"
                          className="px-2 py-1 text-xs"
                          onClick={() => pauseRun.mutate(r.id)}
                          disabled={pauseRun.isPending}
                        >
                          暂停
                        </Button>
                      )}
                      {canResume(r.status) && (
                        <Button
                          variant="ghost"
                          className="px-2 py-1 text-xs"
                          onClick={() => resumeRun.mutate(r.id)}
                          disabled={resumeRun.isPending}
                        >
                          恢复
                        </Button>
                      )}
                      {canCancel(r.status) && (
                        <Button
                          variant="danger"
                          className="px-2 py-1 text-xs"
                          onClick={() => cancelRun.mutate(r.id)}
                          disabled={cancelRun.isPending}
                        >
                          终止
                        </Button>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <EmptyState title="没有匹配的运行" hint="调整状态筛选试试。" />
      )}

      {selected && <AuditPanel runId={selected} onClose={() => setSelected(null)} />}
    </div>
  );
}
