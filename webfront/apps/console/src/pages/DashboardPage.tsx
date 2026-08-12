import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button, Card, Spinner, StatusBadge, useAuth } from "@map/shared";

export function DashboardPage() {
  const { admin } = useAuth();
  const qc = useQueryClient();

  const pause = useQuery({ queryKey: ["pause-status"], queryFn: () => admin.pauseStatus() });
  const members = useQuery({ queryKey: ["members"], queryFn: () => admin.listMembers() });
  const runs = useQuery({
    queryKey: ["admin-runs", { limit: 100 }],
    queryFn: () => admin.listRuns({ limit: 100 }),
  });
  const overview = useQuery({
    queryKey: ["platform-overview"],
    queryFn: () => admin.platformOverview({ by_tenant: 1 }),
  });
  const ov = overview.data as any;

  const unpause = useMutation({
    mutationFn: () => admin.unpauseTenant(),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["pause-status"] }),
  });

  const recent = (runs.data ?? []).slice(0, 10);

  return (
    <div className="mx-auto max-w-5xl overflow-y-auto p-6">
      <h2 className="mb-4 text-lg font-semibold">概览</h2>

      <div className="grid gap-4 sm:grid-cols-3">
        <Card>
          <p className="text-xs text-dim">熔断状态</p>
          <p className="tnum mt-1 text-2xl font-semibold">
            {pause.isLoading ? "…" : pause.data?.tenant_paused ? "已暂停" : "正常"}
          </p>
          {pause.data?.tenant_paused && (
            <div className="mt-2">
              {pause.data.pause_info != null && (
                <p className="mb-2 break-words text-xs text-dim">
                  原因：{typeof pause.data.pause_info === "string"
                    ? pause.data.pause_info
                    : JSON.stringify(pause.data.pause_info)}
                </p>
              )}
              <Button
                variant="danger"
                onClick={() => unpause.mutate()}
                disabled={unpause.isPending}
              >
                解除暂停
              </Button>
            </div>
          )}
        </Card>
        <Card>
          <p className="text-xs text-dim">成员数</p>
          <p className="tnum mt-1 text-2xl font-semibold">
            {members.isLoading ? "…" : (members.data?.length ?? 0)}
          </p>
        </Card>
        <Card>
          <p className="text-xs text-dim">近期运行（最多100）</p>
          <p className="tnum mt-1 text-2xl font-semibold">
            {runs.isLoading ? "…" : (runs.data?.length ?? 0)}
          </p>
        </Card>
      </div>

      <h3 className="mb-2 mt-6 text-xs uppercase tracking-wide text-dim">最近 10 条运行</h3>
      {runs.isLoading ? (
        <div className="flex justify-center py-10">
          <Spinner />
        </div>
      ) : recent.length ? (
        <div className="overflow-hidden rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead className="bg-panel text-dim">
              <tr>
                <th className="px-4 py-3 text-left">运行 ID</th>
                <th className="px-4 py-3 text-left">状态</th>
                <th className="px-4 py-3 text-right">成本</th>
              </tr>
            </thead>
            <tbody>
              {recent.map((r) => (
                <tr key={r.id} className="border-t border-border">
                  <td className="px-4 py-3 font-mono text-xs">{r.id.slice(0, 8)}</td>
                  <td className="px-4 py-3">
                    <StatusBadge status={r.status} />
                  </td>
                  <td className="tnum px-4 py-3 text-right">${(r.usage?.cost_usd ?? 0).toFixed(4)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="text-sm text-dim">暂无运行记录。</p>
      )}

      {ov?.shop && (
        <div className="mt-6">
          <h3 className="mb-3 text-base font-semibold">平台经营</h3>
          <div className="grid gap-4 sm:grid-cols-4">
            <Card><p className="text-xs text-dim">平台 GMV</p>
              <p className="tnum mt-1 text-2xl font-semibold">{(ov.shop.gmv_cents / 100).toFixed(2)}</p></Card>
            <Card><p className="text-xs text-dim">今日订单</p>
              <p className="tnum mt-1 text-2xl font-semibold">{ov.shop.orders_today ?? 0}</p></Card>
            <Card><p className="text-xs text-dim">待发货</p>
              <p className="tnum mt-1 text-2xl font-semibold">{ov.shop.pending_ship ?? 0}</p></Card>
            <Card><p className="text-xs text-dim">低库存</p>
              <p className="tnum mt-1 text-2xl font-semibold">{ov.shop.low_stock ?? 0}</p></Card>
          </div>
          <div className="mt-4 overflow-hidden rounded-lg border border-border">
            <table className="w-full text-sm">
              <thead><tr>
                <th className="px-4 py-3 text-left">商家</th>
                <th className="px-4 py-3 text-left">GMV</th>
                <th className="px-4 py-3 text-left">订单</th>
                <th className="px-4 py-3 text-left">低库存</th>
              </tr></thead>
              <tbody>
                {[...(ov.shop.by_tenant ?? [])].sort((a, b) => b.gmv_cents - a.gmv_cents)
                  .slice(0, 8).map((t: any) => (
                    <tr key={t.tenant_id} className="border-t border-border/60">
                      <td className="px-4 py-3">{t.tenant_name}</td>
                      <td className="px-4 py-3">${(t.gmv_cents / 100).toFixed(2)}</td>
                      <td className="px-4 py-3">{t.orders}</td>
                      <td className="px-4 py-3 text-dim">{t.low_stock}</td>
                    </tr>
                  ))}
              </tbody>
            </table>
          </div>
        </div>
      )}
    </div>
  );
}
