import { useQuery } from "@tanstack/react-query";
import { Card, Spinner, useAuth } from "@thor/shared";
import { QueryError } from "../components/QueryError";

/** Thor control-plane counters only; Commerce owns marketplace metrics. */
export function DashboardPage() {
  const { admin } = useAuth();
  const overview = useQuery({ queryKey: ["platform-overview"], queryFn: () => admin.platformOverview() });
  const metrics = [
    ["租户", overview.data?.tenants], ["用户", overview.data?.users],
    ["禁用用户", overview.data?.disabled_users], ["暂停租户", overview.data?.paused_tenants],
    ["活跃运行", overview.data?.active_runs], ["累计运行", overview.data?.total_runs],
    ["累计 Token", overview.data?.total_tokens],
  ] as const;
  return <div className="mx-auto max-w-6xl space-y-6 p-6">
    <header><p className="text-xs font-semibold uppercase tracking-[.14em] text-dim">Thor platform overview</p>
      <h2 className="mt-1 text-xl font-semibold">Thor 平台总览</h2>
      <p className="mt-1 text-sm text-dim">Thor 自有租户、用户与运行计数；详细 Agent 操作在独立工作台完成。</p>
    </header>
    {overview.isLoading ? <div role="status" aria-label="正在加载平台总览" className="flex justify-center py-12"><Spinner /></div>
      : overview.isError ? <QueryError error={overview.error} onRetry={() => overview.refetch()} label="平台总览加载失败" />
      : <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">{metrics.map(([label, value]) => <Card key={label}>
          <p className="text-xs text-dim">{label}</p><p className="tnum mt-1 text-2xl font-semibold">{value ?? "—"}</p>
        </Card>)}</div>}
  </div>;
}
