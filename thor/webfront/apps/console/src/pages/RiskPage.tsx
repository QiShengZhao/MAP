import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ApiClientError,
  Button,
  Card,
  EmptyState,
  Spinner,
  useAuth,
  type RiskRule,
} from "@thor/shared";

type SubTab = "rules" | "incidents" | "breaker";

// ── 规则 ──
function RulesSection() {
  const { admin } = useAuth();
  const qc = useQueryClient();
  const [err, setErr] = useState("");
  const [form, setForm] = useState({ name: "", expression: "", action: "block", enabled: true });
  const [confirmImpact, setConfirmImpact] = useState(false);

  const { data, isLoading } = useQuery({
    queryKey: ["risk-rules"],
    queryFn: () => admin.listRules(),
  });

  function invalidate() {
    qc.invalidateQueries({ queryKey: ["risk-rules"] });
  }

  const create = useMutation({
    mutationFn: () => admin.createRule(form),
    onSuccess: () => {
      setErr("");
      setForm({ name: "", expression: "", action: "block", enabled: true });
      invalidate();
    },
    onError: (e) => setErr(e instanceof ApiClientError ? e.message : "创建失败"),
  });
  const toggle = useMutation({
    mutationFn: (r: RiskRule) => admin.updateRule(r.id, { enabled: !r.enabled }),
    onSuccess: invalidate,
    onError: (e) => setErr(e instanceof ApiClientError ? e.message : "更新失败"),
  });
  const remove = useMutation({
    mutationFn: (id: string) => admin.deleteRule(id),
    onSuccess: invalidate,
    onError: (e) => setErr(e instanceof ApiClientError ? e.message : "删除失败"),
  });

  // dry-run
  const [expr, setExpr] = useState("");
  const [ctx, setCtx] = useState("{}");
  const [dryErr, setDryErr] = useState("");
  const [dryResult, setDryResult] = useState<{ matched: boolean; detail?: unknown } | null>(null);
  const dryRun = useMutation({
    mutationFn: (payload: { expression: string; context: Record<string, unknown> }) =>
      admin.dryRunRule(payload.expression, payload.context),
    onSuccess: (res) => {
      setDryErr("");
      setDryResult(res);
    },
    onError: (e) => {
      setDryResult(null);
      setDryErr(e instanceof ApiClientError ? e.message : "试运行失败");
    },
  });
  function runDry() {
    setDryErr("");
    setDryResult(null);
    let parsed: Record<string, unknown>;
    try {
      parsed = JSON.parse(ctx) as Record<string, unknown>;
    } catch {
      setDryErr("上下文 JSON 解析失败，请检查格式。");
      return;
    }
    dryRun.mutate({ expression: expr, context: parsed });
  }

  return (
    <div className="space-y-6">
      {err && <p className="text-sm text-err">{err}</p>}

      {isLoading ? (
        <Spinner />
      ) : data?.length ? (
        <div className="overflow-hidden rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead className="bg-panel text-dim">
              <tr>
                <th className="px-4 py-3 text-left">名称</th>
                <th className="px-4 py-3 text-left">表达式</th>
                <th className="px-4 py-3 text-left">动作</th>
                <th className="px-4 py-3 text-left">启用</th>
                <th className="px-4 py-3 text-left">平台级</th>
                <th className="px-4 py-3 text-right">操作</th>
              </tr>
            </thead>
            <tbody>
              {data.map((r) => (
                <tr key={r.id} className="border-t border-border">
                  <td className="px-4 py-3">{r.name}</td>
                  <td className="px-4 py-3 font-mono text-xs text-dim">{r.expression}</td>
                  <td className="px-4 py-3">{r.action}</td>
                  <td className="px-4 py-3">
                    <label className="inline-flex items-center gap-1">
                      <input
                        type="checkbox"
                        checked={r.enabled}
                        disabled={toggle.isPending}
                        onChange={() => toggle.mutate(r)}
                      />
                    </label>
                  </td>
                  <td className="px-4 py-3 text-dim">{r.platform_scope ? "是" : "否"}</td>
                  <td className="px-4 py-3 text-right">
                    <span className="row-actions">
                      <Button
                        variant="danger"
                        className="px-2 py-1 text-xs"
                        onClick={() => remove.mutate(r.id)}
                        disabled={remove.isPending || r.platform_scope}
                      >
                        删除
                      </Button>
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <EmptyState title="还没有风控规则" hint="用下面的表单新建一条。" />
      )}

      <Card>
        <h3 className="mb-3 text-sm font-semibold">新建规则</h3>
        <div className="grid gap-3 sm:grid-cols-2">
          <label className="block">
            <span className="mb-1 block text-xs text-dim">名称</span>
            <input
              value={form.name}
              onChange={(e) => setForm({ ...form, name: e.target.value })}
              className="w-full rounded-md border border-border bg-bg px-3 py-2 outline-none focus:border-accent"
            />
          </label>
          <label className="block">
            <span className="mb-1 block text-xs text-dim">动作</span>
            <input
              value={form.action}
              onChange={(e) => setForm({ ...form, action: e.target.value })}
              placeholder="block / warn / pause"
              className="w-full rounded-md border border-border bg-bg px-3 py-2 outline-none focus:border-accent"
            />
          </label>
          <label className="block sm:col-span-2">
            <span className="mb-1 block text-xs text-dim">表达式</span>
            <input
              value={form.expression}
              onChange={(e) => setForm({ ...form, expression: e.target.value })}
              className="w-full rounded-md border border-border bg-bg px-3 py-2 font-mono text-xs outline-none focus:border-accent"
            />
          </label>
          <label className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={form.enabled}
              onChange={(e) => setForm({ ...form, enabled: e.target.checked })}
            />
            启用
          </label>
          <label className="flex items-center gap-2 text-sm">
            <input
              type="checkbox"
              checked={confirmImpact}
              onChange={(e) => setConfirmImpact(e.target.checked)}
            />
            已确认该规则的阻断影响范围
          </label>
        </div>
        <div className="mt-3 flex justify-end">
          <Button
            onClick={() => create.mutate()}
            disabled={create.isPending || !form.name.trim() || !form.expression.trim() || !confirmImpact}
          >
            创建规则
          </Button>
        </div>
      </Card>

      <Card>
        <h3 className="mb-3 text-sm font-semibold">试运行（dry-run）</h3>
        <label className="mb-3 block">
          <span className="mb-1 block text-xs text-dim">表达式</span>
          <textarea
            value={expr}
            onChange={(e) => setExpr(e.target.value)}
            className="h-16 w-full resize-none rounded-md border border-border bg-bg px-3 py-2 font-mono text-xs outline-none focus:border-accent"
          />
        </label>
        <label className="mb-3 block">
          <span className="mb-1 block text-xs text-dim">上下文（JSON）</span>
          <textarea
            value={ctx}
            onChange={(e) => setCtx(e.target.value)}
            className="h-24 w-full resize-none rounded-md border border-border bg-bg px-3 py-2 font-mono text-xs outline-none focus:border-accent"
          />
        </label>
        <div className="flex items-center gap-3">
          <Button onClick={runDry} disabled={dryRun.isPending || !expr.trim()}>
            试运行
          </Button>
          {dryResult && (
            <span className={dryResult.matched ? "text-ok" : "text-dim"}>
              {dryResult.matched ? "命中 ✓" : "未命中"}
            </span>
          )}
        </div>
        {dryErr && <p className="mt-2 text-sm text-err">{dryErr}</p>}
        {dryResult?.detail != null && (
          <pre className="mt-2 overflow-x-auto whitespace-pre-wrap break-words rounded-md border border-border bg-bg p-2 text-xs">
            {JSON.stringify(dryResult.detail, null, 2)}
          </pre>
        )}
      </Card>
    </div>
  );
}

// ── 事件 ──
function IncidentsSection() {
  const { admin } = useAuth();
  const { data, isLoading } = useQuery({
    queryKey: ["risk-incidents"],
    queryFn: () => admin.listIncidents(),
  });

  if (isLoading) return <Spinner />;
  if (!data?.length) return <EmptyState title="暂无风控事件" />;

  return (
    <div className="overflow-hidden rounded-lg border border-border">
      <table className="w-full text-sm">
        <thead className="bg-panel text-dim">
          <tr>
            <th className="px-3 py-2 text-left font-normal">事件 ID</th>
            <th className="px-3 py-2 text-left font-normal">规则</th>
            <th className="px-3 py-2 text-left font-normal">运行</th>
            <th className="px-3 py-2 text-left font-normal">动作</th>
            <th className="px-3 py-2 text-left font-normal">详情</th>
            <th className="px-3 py-2 text-left font-normal">时间</th>
          </tr>
        </thead>
        <tbody>
          {data.map((i) => (
            <tr key={i.id} className="border-t border-border">
              <td className="px-3 py-2 font-mono text-xs">{i.id.slice(0, 8)}</td>
              <td className="px-3 py-2 text-dim">{i.rule_id ? i.rule_id.slice(0, 8) : "—"}</td>
              <td className="px-3 py-2 text-dim">{i.run_id ? i.run_id.slice(0, 8) : "—"}</td>
              <td className="px-3 py-2">{i.action}</td>
              <td className="px-3 py-2 text-dim">{i.detail ?? "—"}</td>
              <td className="px-3 py-2 text-dim">{i.created_at ?? "—"}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

// ── 熔断 ──
function BreakerSection() {
  const { admin } = useAuth();
  const qc = useQueryClient();
  const { data, isLoading } = useQuery({
    queryKey: ["pause-status"],
    queryFn: () => admin.pauseStatus(),
  });
  const unpause = useMutation({
    mutationFn: () => admin.unpauseTenant(),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["pause-status"] }),
  });

  if (isLoading) return <Spinner />;

  return (
    <Card>
      <p className="text-xs text-dim">熔断状态</p>
      <p className="tnum mt-1 text-2xl font-semibold">{data?.tenant_paused ? "已暂停" : "正常"}</p>
      {data?.pause_info != null && (
        <p className="mt-1 break-words text-sm text-dim">
          原因：{typeof data.pause_info === "string" ? data.pause_info : JSON.stringify(data.pause_info)}
        </p>
      )}
      {data?.throttle != null && (
        <p className="mt-1 text-sm text-dim">限流：{data.throttle}</p>
      )}
      {data?.tenant_paused && (
        <div className="mt-3">
          <Button variant="danger" onClick={() => unpause.mutate()} disabled={unpause.isPending}>
            解除暂停
          </Button>
        </div>
      )}
    </Card>
  );
}

export function RiskPage() {
  const [tab, setTab] = useState<SubTab>("rules");
  const tabs: Array<{ id: SubTab; label: string }> = [
    { id: "rules", label: "规则" },
    { id: "incidents", label: "事件" },
    { id: "breaker", label: "熔断" },
  ];

  return (
    <div className="mx-auto max-w-5xl overflow-y-auto p-6">
      <h2 className="mb-4 text-lg font-semibold">风控</h2>
      <div className="mb-4 flex gap-1">
        {tabs.map((t) => (
          <button
            key={t.id}
            onClick={() => setTab(t.id)}
            className={`rounded-md px-3 py-1.5 text-sm ${
              tab === t.id ? "bg-surface text-accent" : "text-dim hover:bg-surface hover:text-text"
            }`}
          >
            {t.label}
          </button>
        ))}
      </div>

      {tab === "rules" && <RulesSection />}
      {tab === "incidents" && <IncidentsSection />}
      {tab === "breaker" && <BreakerSection />}
    </div>
  );
}
