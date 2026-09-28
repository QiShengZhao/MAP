import { usePlatformCommerce } from "../platformCommerce";
// 平台全渠道订单列表
import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Button, EmptyState, Spinner, type AdminOrder } from "@shop/shared";
import { fmtMoney } from "../components/ui";
import { QueryError } from "../components/QueryError";
import { useCommerceAuth } from "../commerceAuth";

const PAGE_SIZE = 100;

const STATUS: Record<string, { l: string; cls: string }> = {
  pending: { l: "待支付", cls: "bg-yellow-500/15 text-yellow-500" },
  paid: { l: "已支付", cls: "bg-accent/15 text-accent" },
  preparing: { l: "备货中", cls: "bg-accent/15 text-accent" },
  shipped: { l: "运输中", cls: "bg-ok/15 text-ok" },
  delivered: { l: "已完成", cls: "bg-ok/15 text-ok" },
  partially_shipped: { l: "部分发货", cls: "bg-accent/15 text-accent" },
  partially_refunded: { l: "部分退款", cls: "bg-err/15 text-err" },
  fulfilled: { l: "已发货", cls: "bg-ok/15 text-ok" },
  completed: { l: "已完成", cls: "bg-ok/15 text-ok" },
  cancelled: { l: "已取消", cls: "bg-err/15 text-err" },
  refunded: { l: "已退款", cls: "bg-err/15 text-err" },
};

export function CommerceOrdersPage() {
  const admin = usePlatformCommerce();
  const { isPlatformAdmin } = useCommerceAuth();
  const [status, setStatus] = useState("");
  const [q, setQ] = useState("");
  const [page, setPage] = useState(1);
  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: ["admin-orders", status, q, page],
    queryFn: () => admin.platformOrders({ status: status || undefined, q: q || undefined,
      limit: PAGE_SIZE, offset: (page - 1) * PAGE_SIZE }),
    enabled: isPlatformAdmin,
  });
  const orders = data?.orders ?? [];

  if (!isPlatformAdmin) return <p role="alert" className="p-6">仅 Commerce 管理员可查看全平台订单。</p>;
  return (
    <div className="mx-auto max-w-6xl overflow-y-auto p-6">
      <h2 className="mb-1 text-lg font-semibold">全平台订单</h2>
      <p className="mb-4 text-sm text-dim">跨店订单只读视图；具体履约与售后请在所属店铺工作空间处理。</p>
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <select
          className="rounded-md border border-border bg-panel px-2 py-1.5 text-sm outline-none focus:border-accent"
          value={status} onChange={(e) => { setStatus(e.target.value); setPage(1); }}>
          <option value="">全部状态</option>
          {Object.entries(STATUS).map(([k, v]) => <option key={k} value={k}>{v.l}</option>)}
        </select>
        <input
          className="min-w-[220px] rounded-md border border-border bg-panel px-3 py-1.5 text-sm outline-none focus:border-accent"
          placeholder="订单号 / 买家邮箱" value={q} onChange={(e) => { setQ(e.target.value); setPage(1); }} />
      </div>
      <div aria-label="订单分页" className="mb-4 flex items-center gap-3 text-sm text-dim">
        <span>共 {data?.total ?? "—"} 单 · 第 {page} 页</span>
        <Button variant="ghost" disabled={isLoading || page === 1} onClick={() => setPage(value => value - 1)}>上一页</Button>
        <Button variant="ghost" disabled={isLoading || isError || !data || !Number.isFinite(data.total) || page * PAGE_SIZE >= data.total} onClick={() => setPage(value => value + 1)}>下一页</Button>
      </div>
      {isLoading ? (
        <div className="flex justify-center py-10"><Spinner /></div>
      ) : isError ? (
        <QueryError error={error} onRetry={() => refetch()} label="订单数据加载失败" />
      ) : orders.length === 0 ? (
        <EmptyState title="暂无订单" hint="买家下单后会出现在这里" />
      ) : (
        <div className="overflow-hidden rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead>
              <tr>
                <th className="px-4 py-3 text-left">订单号</th>
                <th className="px-4 py-3 text-left">买家</th>
                <th className="px-4 py-3 text-left">金额</th>
                <th className="px-4 py-3 text-left">状态</th>
                <th className="px-4 py-3 text-left">时间</th>
              </tr>
            </thead>
            <tbody>
              {orders.map((o: AdminOrder) => {
                const st = STATUS[o.status] ?? { l: o.status, cls: "bg-surface text-dim" };
                return (
                  <tr key={o.id} className="border-t border-border/60">
                    <td className="px-4 py-3 font-mono text-xs">{o.order_no}</td>
                    <td className="px-4 py-3">{o.buyer_email || "访客"}</td>
                    <td className="px-4 py-3">{fmtMoney(o.total_cents, o.currency)}</td>
                    <td className="px-4 py-3">
                      <span className={`rounded-full px-2 py-0.5 text-xs ${st.cls}`}>{st.l}</span>
                    </td>
                    <td className="px-4 py-3 text-xs text-dim">{new Date(o.created_at).toLocaleString()}</td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
