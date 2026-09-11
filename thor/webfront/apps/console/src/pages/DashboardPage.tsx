import { Link } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { Card, Spinner, useAuth } from "@thor/shared";
import { QueryError } from "../components/QueryError";

function money(cents?: number) {
  return `$${((cents ?? 0) / 100).toFixed(2)}`;
}

/** 仅展示平台与电商监管指标；Agent 运行应在独立 Agent 工作台查看。 */
export function DashboardPage() {
  const { admin } = useAuth();
  const overview = useQuery({
    queryKey: ["platform-overview"],
    queryFn: () => admin.platformOverview({ by_tenant: 1 }),
  });
  const shop = (overview.data as { shop?: Record<string, any> } | undefined)?.shop;
  const merchants = Array.isArray(shop?.by_tenant) ? shop.by_tenant : [];

  return (
    <div className="mx-auto max-w-6xl space-y-6 overflow-y-auto p-6">
      <div>
        <p className="text-xs font-semibold uppercase tracking-[.14em] text-dim">Platform overview</p>
        <div className="flex items-center justify-between"><h2 className="mt-1 text-xl font-semibold">平台经营总览</h2><Link to="/screen" className="rounded-lg bg-accent px-4 py-2 text-sm text-white">打开全商城大屏 ↗</Link></div>
        <p className="mt-1 text-sm text-dim">
          面向跨租户的商家、交易、结算与平台运行监管；Agent 相关操作已从此处移出。
        </p>
      </div>

      {overview.isLoading ? (
        <div className="flex justify-center py-12"><Spinner /></div>
      ) : overview.isError ? (
        <QueryError error={overview.error} onRetry={() => overview.refetch()} label="经营总览加载失败" />
      ) : (
        <>
          <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
            <Card><p className="text-xs text-dim">平台 GMV</p>
              <p className="tnum mt-1 text-2xl font-semibold">{money(shop?.gmv_cents)}</p></Card>
            <Card><p className="text-xs text-dim">今日订单</p>
              <p className="tnum mt-1 text-2xl font-semibold">{shop?.orders_today ?? 0}</p></Card>
            <Card><p className="text-xs text-dim">待发货</p>
              <p className="tnum mt-1 text-2xl font-semibold">{shop?.pending_ship ?? 0}</p></Card>
            <Card><p className="text-xs text-dim">低库存提醒</p>
              <p className="tnum mt-1 text-2xl font-semibold">{shop?.low_stock ?? 0}</p></Card>
          </div>

          <Card>
            <div className="mb-4 flex items-end justify-between gap-4">
              <div><h3 className="text-base font-semibold">商家经营概览</h3>
                <p className="mt-1 text-sm text-dim">按 GMV 排序，仅用于平台监管与异常发现。</p></div>
              <span className="text-sm text-dim">{merchants.length} 个商家</span>
            </div>
            {merchants.length ? (
              <div className="overflow-x-auto rounded-lg border border-border">
                <table className="w-full text-sm">
                  <thead><tr>
                    <th className="px-4 py-3 text-left">商家</th>
                    <th className="px-4 py-3 text-right">GMV</th>
                    <th className="px-4 py-3 text-right">订单</th>
                    <th className="px-4 py-3 text-right">低库存</th>
                  </tr></thead>
                  <tbody>
                    {[...merchants].sort((a, b) => (b.gmv_cents ?? 0) - (a.gmv_cents ?? 0)).slice(0, 12).map((tenant) => (
                      <tr key={tenant.tenant_id} className="border-t border-border/60">
                        <td className="px-4 py-3 font-medium">{tenant.tenant_name || tenant.tenant_id}</td>
                        <td className="tnum px-4 py-3 text-right">{money(tenant.gmv_cents)}</td>
                        <td className="tnum px-4 py-3 text-right">{tenant.orders ?? 0}</td>
                        <td className="tnum px-4 py-3 text-right text-dim">{tenant.low_stock ?? 0}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            ) : <p className="py-8 text-center text-sm text-dim">暂无商家经营数据。</p>}
          </Card>
        </>
      )}
    </div>
  );
}
