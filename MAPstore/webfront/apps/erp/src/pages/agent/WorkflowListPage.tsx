import { useState } from "react";
import { Link } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ApiClientError,
  Button,
  Card,
  EmptyState,
  Spinner,
  useAuth,
  type WorkflowDef,
  type WorkflowRun,
} from "@shop/shared";
import { agentApi } from "../../agentApi";

const RUN_BADGE: Record<string, string> = {
  completed: "bg-ok/15 text-ok",
  running: "bg-accent/15 text-accent",
  queued: "border border-border text-dim",
  awaiting_approval: "bg-amber/15 text-amber",
  failed: "bg-err/15 text-err",
  cancelled: "border border-border text-dim",
};

function runStatusText(s: string) {
  const t: Record<string, string> = {
    completed: "成功",
    running: "运行中",
    queued: "排队中",
    awaiting_approval: "待审批",
    failed: "失败",
    cancelled: "已取消",
  };
  return t[s] ?? s;
}

/** 编排列表：新建 / 编辑（画布）/ 启用切换 / 触发运行 / 删除。 */
export function WorkflowsPage() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const [err, setErr] = useState("");
  const [creating, setCreating] = useState(false);
  const [name, setName] = useState("");
  const [desc, setDesc] = useState("");
  const [triggering, setTriggering] = useState<WorkflowDef | null>(null);
  const [payloadText, setPayloadText] = useState("{}");

  const { data, isLoading } = useQuery({
    queryKey: ["workflows"],
    queryFn: () => agentApi(api).agentWorkflows(),
  });

  // 最近运行记录：按编排分组取最新一条，展示运行状态
  const recentRuns = useQuery({
    queryKey: ["workflow-runs-recent"],
    queryFn: () => agentApi(api).agentWorkflowRuns({ limit: 200 }),
  });
  const latestByWf = new Map<string, WorkflowRun>();
  for (const r of recentRuns.data ?? []) {
    if (!latestByWf.has(r.workflow_id)) latestByWf.set(r.workflow_id, r);
  }

  function invalidate() {
    qc.invalidateQueries({ queryKey: ["workflows"] });
  }
  function onErr(e: unknown) {
    setErr(e instanceof ApiClientError ? e.message : "操作失败");
  }

  const create = useMutation({
    mutationFn: () =>
      agentApi(api).createAgentWorkflow({ name: name.trim(), description: desc.trim(), nodes: [], edges: [], enabled: true }),
    onSuccess: (res) => {
      setErr("");
      setCreating(false);
      setName("");
      setDesc("");
      invalidate();
      // 直接进入画布编辑
      window.location.href = `/agent/workflows/${res.id}/edit`;
    },
    onError: onErr,
  });

  const toggle = useMutation({
    mutationFn: (w: WorkflowDef) =>
      agentApi(api).updateAgentWorkflow(w.id, { ...w, enabled: !w.enabled }),
    onSuccess: () => {
      setErr("");
      invalidate();
    },
    onError: onErr,
  });

  const remove = useMutation({
    mutationFn: (id: string) => agentApi(api).deleteAgentWorkflow(id),
    onSuccess: () => {
      setErr("");
      invalidate();
    },
    onError: onErr,
  });

  const trigger = useMutation({
    mutationFn: ({ id, payload }: { id: string; payload: Record<string, unknown> }) =>
      agentApi(api).triggerAgentWorkflow(id, payload),
    onSuccess: (res) => {
      setErr("");
      setTriggering(null);
      window.location.href = `/agent/workflow-runs/${res.run_id}`;
    },
    onError: onErr,
  });

  function onTrigger() {
    if (!triggering) return;
    let payload: Record<string, unknown>;
    try {
      payload = JSON.parse(payloadText) as Record<string, unknown>;
    } catch {
      setErr("触发参数不是合法 JSON。");
      return;
    }
    trigger.mutate({ id: triggering.id, payload });
  }

  return (
    <div className="mx-auto max-w-5xl overflow-y-auto p-6">
      <div className="mb-4 flex items-center justify-between">
        <div>
          <h2 className="text-lg font-semibold">Agent 编排</h2>
          <p className="text-sm text-dim">
            多智能体分层处理业务：agent 通过 MCP 处理业务，skill 作为业务 SOP 指导。
          </p>
        </div>
        <Button onClick={() => setCreating(true)}>新建编排</Button>
      </div>

      {err && <p className="mb-3 text-sm text-err">{err}</p>}

      {creating && (
        <Card className="mb-4">
          <h3 className="mb-3 text-sm font-semibold">新建编排</h3>
          <div className="grid gap-3">
            <label className="block">
              <span className="mb-1 block text-xs text-dim">名称</span>
              <input
                value={name}
                onChange={(e) => setName(e.target.value)}
                placeholder="如：ERP 订单履约"
                className="w-full rounded-md border border-border bg-bg px-3 py-2 outline-none focus:border-accent"
              />
            </label>
            <label className="block">
              <span className="mb-1 block text-xs text-dim">描述</span>
              <input
                value={desc}
                onChange={(e) => setDesc(e.target.value)}
                placeholder="可选"
                className="w-full rounded-md border border-border bg-bg px-3 py-2 outline-none focus:border-accent"
              />
            </label>
          </div>
          <div className="mt-3 flex justify-end gap-2">
            <Button variant="ghost" onClick={() => setCreating(false)}>
              取消
            </Button>
            <Button
              onClick={() => create.mutate()}
              disabled={create.isPending || !name.trim()}
            >
              创建并编辑
            </Button>
          </div>
        </Card>
      )}

      {isLoading ? (
        <Spinner />
      ) : data?.length ? (
        <div className="space-y-3">
          {data.map((w) => {
            const latest = latestByWf.get(w.id);
            const runAt = latest?.finished_at ?? latest?.started_at;
            return (
            <Card key={w.id} className="flex items-center gap-4">
              <div className="min-w-0 flex-1">
                <div className="flex items-center gap-2">
                  <span className="font-medium">{w.name}</span>
                  <span
                    className={`rounded-full px-2 py-0.5 text-[11px] ${
                      w.enabled
                        ? "bg-ok/15 text-ok"
                        : "border border-border text-dim"
                    }`}
                  >
                    {w.enabled ? "已启用" : "已停用"}
                  </span>
                  {latest && (
                    <span
                      className={`rounded-full px-2 py-0.5 text-[11px] ${
                        RUN_BADGE[latest.status] ??
                        "border border-border text-dim"
                      }`}
                      title={latest.id}
                    >
                      最近{runStatusText(latest.status)}
                    </span>
                  )}
                </div>
                {w.description && (
                  <p className="mt-0.5 truncate text-sm text-dim">
                    {w.description}
                  </p>
                )}
                <p className="mt-1 text-xs text-dim">
                  {w.nodes.length} 节点 · {w.edges.length} 条连线
                  {runAt && ` · ${new Date(runAt).toLocaleString()}`}
                </p>
              </div>
              <div className="flex shrink-0 items-center gap-2">
                <Button
                  variant="ghost"
                  className="px-2 py-1 text-xs"
                  onClick={() => setTriggering(w)}
                >
                  运行
                </Button>
                <Link to={`/agent/workflows/${w.id}/edit`}>
                  <Button variant="ghost" className="px-2 py-1 text-xs">
                    画布编辑
                  </Button>
                </Link>
                <Button
                  variant="ghost"
                  className="px-2 py-1 text-xs"
                  onClick={() => toggle.mutate(w)}
                  disabled={toggle.isPending}
                >
                  {w.enabled ? "停用" : "启用"}
                </Button>
                <Button
                  variant="danger"
                  className="px-2 py-1 text-xs"
                  onClick={() => remove.mutate(w.id)}
                  disabled={remove.isPending}
                >
                  删除
                </Button>
              </div>
            </Card>
            );
          })}
        </div>
      ) : (
        <EmptyState
          title="还没有编排"
          hint="点击右上角「新建编排」，用画布把多个 agent 串成业务流。"
        />
      )}

      {triggering && (
        <div className="fixed inset-0 z-40 animate-fade-in bg-black/40" onClick={() => setTriggering(null)}>
          <div className="absolute inset-y-0 right-0 flex max-h-full w-full animate-slide-in-right flex-col rounded-l-[20px] border border-border/60 bg-white/85 shadow-2xl backdrop-blur-2xl max-w-md" onClick={(e) => e.stopPropagation()}>
            <header className="flex shrink-0 items-center justify-between px-6 py-4">
              <h3 className="text-sm font-semibold">
                运行编排：{triggering.name}
              </h3>
              <button onClick={() => setTriggering(null)} className="flex h-7 w-7 items-center justify-center rounded-full text-dim transition-colors hover:bg-surface hover:text-text" title="关闭">✕</button>
            </header>
            <div className="flex-1 overflow-y-auto px-6 pb-6">
              <p className="mb-3 text-xs text-dim">
                触发参数会作为 {"{{trigger.xxx}}"} 模板变量注入节点。
              </p>
              <textarea
                value={payloadText}
                onChange={(e) => setPayloadText(e.target.value)}
                rows={6}
                className="w-full resize-none rounded-md border border-border bg-white px-3 py-2 font-mono text-xs outline-none focus:border-accent"
              />
              <div className="mt-3 flex justify-end gap-2">
                <Button variant="ghost" onClick={() => setTriggering(null)}>
                  取消
                </Button>
                <Button onClick={onTrigger} disabled={trigger.isPending}>
                  开始运行
                </Button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
