import { useEffect, useState } from "react";
import { useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ApiClientError,
  Button,
  EmptyState,
  Spinner,
  useAuth,
  type WorkflowNodeRun,
  type WorkflowRun,
} from "@shop/shared";
import { agentApi } from "../../agentApi";

const STATUS_STYLE: Record<string, string> = {
  queued: "border border-border text-dim",
  running: "bg-accent/15 text-accent",
  awaiting_approval: "bg-amber/15 text-amber",
  completed: "bg-ok/15 text-ok",
  failed: "bg-err/15 text-err",
  cancelled: "border border-border text-dim",
};

function statusText(s: string) {
  const map: Record<string, string> = {
    queued: "排队中",
    running: "运行中",
    awaiting_approval: "等待审批",
    completed: "已完成",
    failed: "失败",
    cancelled: "已取消",
  };
  return map[s] ?? s;
}

/** 编排运行记录：列表 + 详情（节点状态/输出）+ 取消/恢复。 */
export function WorkflowRunsPage() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const [params] = useSearchParams();
  const { runId } = useParams();
  const navigate = useNavigate();
  const [err, setErr] = useState("");
  const [detail, setDetail] = useState<WorkflowRun | null>(null);

  const { data, isLoading } = useQuery({
    queryKey: ["workflow-runs", params.get("workflow_id") ?? ""],
    queryFn: () =>
      agentApi(api).agentWorkflowRuns({
        workflow_id: params.get("workflow_id") ?? undefined,
        limit: 50,
      }),
  });

  function invalidate() {
    qc.invalidateQueries({ queryKey: ["workflow-runs"] });
    qc.invalidateQueries({ queryKey: ["workflow-run"] });
  }
  function onErr(e: unknown) {
    setErr(e instanceof ApiClientError ? e.message : "操作失败");
  }

  const openDetail = useMutation({
    mutationFn: (runId: string) => agentApi(api).agentWorkflowRun(runId),
    onSuccess: (run) => {
      setErr("");
      setDetail(run);
      navigate(`/agent/workflow-runs/${run.id}`, { replace: true });
    },
    onError: onErr,
  });

  useEffect(() => {
    if (runId) openDetail.mutate(runId);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [runId]);

  const cancel = useMutation({
    mutationFn: (runId: string) => agentApi(api).cancelAgentWorkflowRun(runId),
    onSuccess: () => {
      setErr("");
      invalidate();
    },
    onError: onErr,
  });

  const resume = useMutation({
    mutationFn: (runId: string) => agentApi(api).resumeAgentWorkflowRun(runId),
    onSuccess: () => {
      setErr("");
      invalidate();
    },
    onError: onErr,
  });

  return (
    <div className="mx-auto max-w-6xl overflow-y-auto p-6">
      <h2 className="mb-4 text-lg font-semibold">编排运行记录</h2>
      {err && <p className="mb-3 text-sm text-err">{err}</p>}

      {isLoading ? (
        <Spinner />
      ) : data?.length ? (
        <div className="overflow-hidden rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead className="bg-panel text-dim">
              <tr>
                <th className="px-4 py-3 text-left">编排</th>
                <th className="px-4 py-3 text-left">状态</th>
                <th className="px-4 py-3 text-left">触发</th>
                <th className="px-4 py-3 text-left">开始时间</th>
                <th className="px-4 py-3 text-left">错误</th>
                <th className="px-4 py-3 text-right">操作</th>
              </tr>
            </thead>
            <tbody>
              {data.map((r) => (
                <tr key={r.id} className="border-t border-border">
                  <td className="px-4 py-3">
                    <button
                      className="font-medium text-accent hover:underline"
                      onClick={() => openDetail.mutate(r.id)}
                    >
                      {r.workflow_name || r.workflow_id}
                    </button>
                  </td>
                  <td className="px-4 py-3">
                    <span
                      className={`rounded-full px-2 py-0.5 text-[11px] ${
                        STATUS_STYLE[r.status] ?? "border border-border text-dim"
                      }`}
                    >
                      {statusText(r.status)}
                    </span>
                  </td>
                  <td className="px-4 py-3 text-dim">{r.trigger}</td>
                  <td className="px-4 py-3 text-dim">
                    {r.started_at
                      ? new Date(r.started_at).toLocaleString()
                      : "—"}
                  </td>
                  <td className="max-w-[240px] truncate px-4 py-3 text-dim">
                    {r.error ?? "—"}
                  </td>
                  <td className="px-4 py-3 text-right">
                    <span className="row-actions">
                    {(r.status === "queued" ||
                      r.status === "running" ||
                      r.status === "awaiting_approval") && (
                      <Button
                        variant="ghost"
                        className="px-2 py-1 text-xs"
                        onClick={() => cancel.mutate(r.id)}
                        disabled={cancel.isPending}
                      >
                        取消
                      </Button>
                    )}
                    {(r.status === "failed" || r.status === "cancelled") && (
                      <Button
                        variant="ghost"
                        className="px-2 py-1 text-xs"
                        onClick={() => resume.mutate(r.id)}
                        disabled={resume.isPending}
                      >
                        恢复
                      </Button>
                    )}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <EmptyState
          title="还没有运行记录"
          hint="在「编排」页点击运行，或在画布中触发。"
        />
      )}

      {detail && (
        <RunDetail
          run={detail}
          onClose={() => {
            setDetail(null);
            navigate("/agent/workflow-runs", { replace: true });
          }}
        />
      )}
    </div>
  );
}

function NodeBadge({ node }: { node: WorkflowNodeRun }) {
  const style: Record<string, string> = {
    pending: "border border-border text-dim",
    running: "bg-accent/15 text-accent",
    completed: "bg-ok/15 text-ok",
    failed: "bg-err/15 text-err",
    skipped: "border border-border text-dim",
  };
  return (
    <span
      className={`rounded-full px-2 py-0.5 text-[11px] ${
        style[node.status] ?? "border border-border text-dim"
      }`}
    >
      {node.status}
    </span>
  );
}

function durText(a?: string, b?: string) {
  if (!a || !b) return "";
  const s = Math.max(
    0,
    Math.round((new Date(b).getTime() - new Date(a).getTime()) / 1000),
  );
  return s < 60 ? `${s}s` : `${Math.floor(s / 60)}m${s % 60}s`;
}

function RunDetail({
  run,
  onClose,
}: {
  run: WorkflowRun;
  onClose: () => void;
}) {
  const { api } = useAuth();
  const [err, setErr] = useState("");
  // 打开详情时自动展开第一个失败节点，便于快速定位根因
  const [expanded, setExpanded] = useState<string | null>(
    () => run.nodes?.find((n) => n.status === "failed")?.node_id ?? null,
  );

  const cancel = useMutation({
    mutationFn: (runId: string) => agentApi(api).cancelAgentWorkflowRun(runId),
    onSuccess: () => {
      setErr("");
      onClose();
      window.location.reload();
    },
    onError: (e) =>
      setErr(e instanceof ApiClientError ? e.message : "操作失败"),
  });

  return (
    <div className="fixed inset-0 z-40 animate-fade-in bg-black/40" onClick={onClose}>
      <div className="absolute inset-y-0 right-0 flex max-h-full w-full animate-slide-in-right flex-col rounded-l-[20px] border border-border/60 bg-white/85 shadow-2xl backdrop-blur-2xl max-w-2xl" onClick={(e) => e.stopPropagation()}>
        <header className="flex shrink-0 items-center justify-between gap-3 px-6 py-4">
          <div className="min-w-0">
            <h3 className="truncate text-sm font-semibold">
              {run.workflow_name || "运行详情"}
            </h3>
            <p className="mt-0.5 truncate text-xs text-dim">
              {run.id} · {statusText(run.status)}
              {run.error && <span className="ml-2 text-err">{run.error}</span>}
            </p>
            {run.parent_run_id && (
              <p className="mt-0.5 text-[11px] text-dim">
                子流程 · 父运行 {run.parent_run_id}
                {run.parent_node_id ? `（节点 ${run.parent_node_id}）` : ""}
              </p>
            )}
          </div>
          <div className="flex shrink-0 items-center gap-2">
            {(run.status === "queued" ||
              run.status === "running" ||
              run.status === "awaiting_approval") && (
              <Button
                variant="danger"
                className="px-2 py-1 text-xs"
                onClick={() => cancel.mutate(run.id)}
                disabled={cancel.isPending}
              >
                取消运行
              </Button>
            )}
            <button onClick={onClose} className="flex h-7 w-7 items-center justify-center rounded-full text-dim transition-colors hover:bg-surface hover:text-text" title="关闭">✕</button>
          </div>
        </header>
        <div className="flex-1 overflow-y-auto px-6 pb-6">
        {err && <p className="mb-2 text-sm text-err">{err}</p>}

        {run.trigger_payload && Object.keys(run.trigger_payload).length > 0 && (
          <div className="mb-3 rounded-md border border-border bg-bg p-2">
            <p className="mb-1 text-xs font-semibold text-dim">触发参数</p>
            <pre className="whitespace-pre-wrap break-all font-mono text-xs">
              {JSON.stringify(run.trigger_payload, null, 2)}
            </pre>
          </div>
        )}

        <div className="space-y-2">
          {run.nodes?.map((n) => (
            <div key={n.node_id} className="rounded-md border border-border">
              <button
                className="flex w-full items-center gap-2 px-3 py-2 text-left"
                onClick={() =>
                  setExpanded(expanded === n.node_id ? null : n.node_id)
                }
              >
                <span className="font-medium">{n.node_name || n.node_id}</span>
                <span className="text-xs text-dim">{n.node_type}</span>
                {(n.iter ?? 0) > 0 && (
                  <span className="rounded bg-cyan/10 px-1.5 py-0.5 text-[11px] text-cyan">
                    第 {n.iter} 轮
                  </span>
                )}
                <NodeBadge node={n} />
                {n.attempts > 0 && (
                  <span className="text-xs text-dim">
                    重试 {n.attempts} 次
                  </span>
                )}
                <span className="flex-1" />
                {(n.status === "completed" || n.status === "failed") &&
                  durText(n.started_at, n.finished_at) && (
                    <span className="text-xs text-dim">
                      耗时 {durText(n.started_at, n.finished_at)}
                    </span>
                  )}
                <span className="text-xs text-dim">▾</span>
              </button>
              {expanded === n.node_id && (
                <div className="space-y-2 border-t border-border p-3 text-xs">
                  {n.error && (
                    <p className="text-err">错误：{n.error}</p>
                  )}
                  {n.input !== undefined && (
                    <div>
                      <p className="mb-1 font-semibold text-dim">输入上下文</p>
                      <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-all rounded bg-bg p-2 font-mono">
                        {JSON.stringify(n.input, null, 2)}
                      </pre>
                    </div>
                  )}
                  {n.output !== undefined && (
                    <div>
                      <p className="mb-1 font-semibold text-dim">输出</p>
                      <pre className="max-h-40 overflow-auto whitespace-pre-wrap break-all rounded bg-bg p-2 font-mono">
                        {JSON.stringify(n.output, null, 2)}
                      </pre>
                    </div>
                  )}
                </div>
              )}
            </div>
          ))}
        </div>
        </div>
      </div>
    </div>
  );
}
