import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Card, EmptyState, Spinner, useAuth } from "@thor/shared";

export function RsiPage() {
  const { admin } = useAuth();
  const qc = useQueryClient();
  const jobsQ = useQuery({ queryKey: ["rsi-jobs"], queryFn: () => admin.rsiJobs({ limit: 200 }) });
  const deploymentsQ = useQuery({
    queryKey: ["rsi-deployments"],
    queryFn: () => admin.rsiDeployments({ limit: 200 }),
  });
  const pacingQ = useQuery({
    queryKey: ["rsi-pacing", "prod"],
    queryFn: () => admin.rsiPacing({ env: "prod" }),
  });
  const routePoliciesQ = useQuery({
    queryKey: ["rsi-model-route-policies"],
    queryFn: () => admin.rsiModelRoutePolicies({ limit: 200 }),
  });
  const rollback = useMutation({
    mutationFn: ({ id, reason }: { id: string; reason: string }) =>
      admin.rsiRollbackModelRoutePolicy(id, {
        idempotency_key: crypto.randomUUID(),
        reason,
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["rsi-model-route-policies"] }),
  });
  const jobs = jobsQ.data?.jobs ?? [];
  const deployments = deploymentsQ.data?.deployments ?? [];
  const candidates = jobs.flatMap((job) => job.candidates);
  const applied = candidates.filter((candidate) => candidate.applied).length;
  const failed = candidates.filter((candidate) => candidate.status === "failed").length;
  const routePolicies = routePoliciesQ.data?.policies ?? [];
  const activeRoutes = routePolicies.filter((policy) => policy.status === "active");

  return (
    <div className="mx-auto max-w-7xl overflow-y-auto p-6">
      <div className="mb-6">
        <h2 className="text-lg font-semibold">RSI Operations</h2>
        <p className="mt-1 text-sm text-dim">
          自优化任务、L 级状态、部署历史与审批审计。所有数据来自平台 API，不在前端生成状态。
        </p>
      </div>

      <div className="mb-4 grid gap-3 sm:grid-cols-4">
        <Kpi label="OptimizationJob" value={jobs.length} />
        <Kpi label="候选总数" value={candidates.length} />
        <Kpi label="已应用" value={applied} />
        <Kpi label="失败候选" value={failed} tone={failed ? "text-err" : undefined} />
        <Kpi label="生效模型路由" value={activeRoutes.length} />
      </div>

      <Card className="mb-4">
        <div className="flex flex-wrap items-center justify-between gap-4">
          <div>
            <div className="font-medium">生产 pacing 剩余配额</div>
            <div className="mt-1 text-xs text-dim">滚动 7 天窗口 · 后端策略与部署史实时统计</div>
          </div>
          {pacingQ.isLoading ? <Spinner /> : pacingQ.data ? (
            <div className="flex items-baseline gap-3">
              <span className="text-3xl font-semibold tnum">{pacingQ.data.usage.remaining}</span>
              <span className="text-sm text-dim">/ {pacingQ.data.policy.weekly_cap}</span>
              <span className="text-xs text-dim">已用 {pacingQ.data.usage.deployed_count}</span>
            </div>
          ) : <span className="text-sm text-dim">暂无配额数据</span>}
        </div>
      </Card>

      <div className="grid gap-4 lg:grid-cols-[1.25fr_1fr]">
        <Card className="overflow-hidden p-0">
          <div className="border-b border-border px-4 py-3 font-medium">优化任务与 L 级状态</div>
          {jobsQ.isLoading ? <div className="p-6"><Spinner /></div> : jobs.length ? (
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead><tr>
                  <th className="px-4 py-3 text-left">job</th>
                  <th className="px-4 py-3 text-left">目标</th>
                  <th className="px-4 py-3 text-left">状态</th>
                  <th className="px-4 py-3 text-left">候选 / L 级</th>
                  <th className="px-4 py-3 text-left">更新时间</th>
                </tr></thead>
                <tbody>{jobs.map((job) => (
                  <tr key={job.id} className="border-t border-border">
                    <td className="px-4 py-3 font-medium text-accent">{job.id}</td>
                    <td className="px-4 py-3">{job.objective_metric}</td>
                    <td className="px-4 py-3"><Status status={job.status} /></td>
                    <td className="px-4 py-3 text-dim">
                      {job.candidates.length ? job.candidates.map((candidate) => candidate.rsi_level).join(", ") : "—"}
                    </td>
                    <td className="px-4 py-3 text-dim">{formatDate(job.updated_at)}</td>
                  </tr>
                ))}</tbody>
              </table>
            </div>
          ) : <EmptyState title="暂无 OptimizationJob" hint="任务通过统一 Job 持久化后会显示在这里。" />}
        </Card>

        <Card className="overflow-hidden p-0">
          <div className="border-b border-border px-4 py-3 font-medium">部署历史</div>
          {deploymentsQ.isLoading ? <div className="p-6"><Spinner /></div> : deployments.length ? (
            <div className="divide-y divide-border">
              {deployments.map((deployment) => (
                <div key={deployment.id} className="px-4 py-3">
                  <div className="flex items-center justify-between gap-3">
                    <span className="truncate font-medium">{deployment.resource_key}</span>
                    <span className="rounded-full border border-border px-2 py-0.5 text-[11px] text-dim">
                      {deployment.level || "—"}
                    </span>
                  </div>
                  <div className="mt-1 text-xs text-dim">
                    {deployment.env} · {formatDate(deployment.deployed_at)}
                  </div>
                  {deployment.change_summary && <div className="mt-1 text-xs text-dim">{deployment.change_summary}</div>}
                </div>
              ))}
            </div>
          ) : <EmptyState title="暂无部署记录" hint="部署成功并写入 RSI history 后会显示在这里。" />}
        </Card>
      </div>

      <Card className="mt-4 overflow-hidden p-0">
        <div className="border-b border-border px-4 py-3">
          <div className="font-medium">模型路由策略</div>
          <div className="mt-1 text-xs text-dim">
            权重只来自已批准并留有人工审计的 OptimizationJob；回滚会追加版本，不改写历史。
          </div>
        </div>
        {routePoliciesQ.isLoading ? <div className="p-6"><Spinner /></div> : routePolicies.length ? (
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead><tr>
                <th className="px-4 py-3 text-left">目标 / 环境</th>
                <th className="px-4 py-3 text-left">版本</th>
                <th className="px-4 py-3 text-left">Provider 权重</th>
                <th className="px-4 py-3 text-left">来源</th>
                <th className="px-4 py-3 text-left">操作</th>
              </tr></thead>
              <tbody>{routePolicies.map((policy) => (
                <tr key={policy.id} className="border-t border-border">
                  <td className="px-4 py-3">
                    <div className="font-medium">{policy.target}</div>
                    <div className="text-xs text-dim">{policy.env} · {policy.status}</div>
                  </td>
                  <td className="px-4 py-3 tnum">v{policy.version} · {policy.operation}</td>
                  <td className="px-4 py-3 text-dim">
                    {Object.entries(policy.weights)
                      .map(([provider, weight]) => `${provider} ${(weight * 100).toFixed(1)}%`)
                      .join(" · ")}
                  </td>
                  <td className="px-4 py-3 text-xs text-dim">
                    {policy.source_job_id || "rollback"}<br />{formatDate(policy.created_at)}
                  </td>
                  <td className="px-4 py-3">
                    {policy.status === "active" && policy.previous_policy_id ? (
                      <button
                        className="text-err hover:underline disabled:opacity-50"
                        disabled={rollback.isPending}
                        onClick={() => {
                          const reason = window.prompt("请输入回滚原因（将追加新版本）：");
                          if (reason?.trim()) rollback.mutate({ id: policy.id, reason: reason.trim() });
                        }}
                      >回滚上一版</button>
                    ) : <span className="text-dim">—</span>}
                  </td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        ) : <EmptyState title="暂无模型路由策略" hint="已审计的 MODEL candidate 落地后会在这里显示。" />}
        {rollback.isError && <div className="border-t border-border px-4 py-3 text-sm text-err">回滚失败，请刷新后核对 active 版本。</div>}
      </Card>
    </div>
  );
}

function Kpi({ label, value, tone }: { label: string; value: number; tone?: string }) {
  return <Card><div className="text-xs text-dim">{label}</div><div className={`mt-2 text-2xl font-semibold tnum ${tone ?? ""}`}>{value}</div></Card>;
}

function Status({ status }: { status: string }) {
  const color = status === "closed" || status === "ranked" ? "text-ok border-ok" : status === "failed" ? "text-err border-err" : "text-accent border-accent";
  return <span className={`rounded-full border px-2 py-0.5 text-[11px] ${color}`}>{status}</span>;
}

function formatDate(value?: string | null) {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.valueOf()) ? value : date.toLocaleString("zh-CN");
}
