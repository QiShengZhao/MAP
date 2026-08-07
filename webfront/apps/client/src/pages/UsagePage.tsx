import { useQuery } from "@tanstack/react-query";
import { Card, Spinner, useAuth } from "@map/shared";

export function UsagePage() {
  const { user } = useAuth();
  const summary = useQuery({ queryKey: ["usage-summary"], queryFn: () => user.usageSummary() });
  const budget = useQuery({ queryKey: ["budget"], queryFn: () => user.budget() });
  const forecast = useQuery({ queryKey: ["budget-forecast"], queryFn: () => user.budgetForecast() });
  const billing = useQuery({ queryKey: ["billing"], queryFn: () => user.billing() });

  return (
    <div className="mx-auto max-w-4xl overflow-y-auto p-6">
      <h2 className="mb-4 text-lg font-semibold">用量与预算</h2>

      <div className="grid gap-4 sm:grid-cols-3">
        <Card>
          <p className="text-xs text-dim">已消耗</p>
          <p className="mt-1 text-2xl font-semibold">${(budget.data?.used_usd ?? 0).toFixed(3)}</p>
        </Card>
        <Card>
          <p className="text-xs text-dim">预算上限</p>
          <p className="mt-1 text-2xl font-semibold">
            {budget.data?.limit_usd != null ? `$${budget.data.limit_usd.toFixed(2)}` : "无限制"}
          </p>
        </Card>
        <Card>
          <p className="text-xs text-dim">预算预测</p>
          <p className="mt-1 text-2xl font-semibold capitalize">
            {forecast.data?.forecast?.level ?? "—"}
          </p>
        </Card>
      </div>

      {billing.data && (
        <Card className="mt-4">
          <p className="text-xs text-dim">当前套餐</p>
          <p className="mt-1 text-lg font-medium">
            {billing.data.plan} · <span className="text-dim">{billing.data.status}</span>
          </p>
        </Card>
      )}

      <h3 className="mb-2 mt-6 text-xs uppercase tracking-wide text-dim">按类型统计</h3>
      {summary.isLoading ? (
        <Spinner />
      ) : summary.data && Object.keys(summary.data).length ? (
        <div className="overflow-hidden rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead className="bg-panel text-dim">
              <tr>
                <th className="px-3 py-2 text-left font-normal">类型</th>
                <th className="px-3 py-2 text-right font-normal">输入 tokens</th>
                <th className="px-3 py-2 text-right font-normal">输出 tokens</th>
                <th className="px-3 py-2 text-right font-normal">成本</th>
              </tr>
            </thead>
            <tbody>
              {Object.entries(summary.data).map(([kind, u]) => (
                <tr key={kind} className="border-t border-border">
                  <td className="px-3 py-2">{kind}</td>
                  <td className="px-3 py-2 text-right">{u.tokens?.prompt ?? 0}</td>
                  <td className="px-3 py-2 text-right">{u.tokens?.completion ?? 0}</td>
                  <td className="px-3 py-2 text-right">${(u.cost_usd ?? 0).toFixed(4)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="text-sm text-dim">暂无用量数据。</p>
      )}
    </div>
  );
}
