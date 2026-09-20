import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { ApiClientError, Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi, type ShopOrder } from "../api";
import { Badge, Card, Modal, PageHeader, Pagination, Table, fmtMoney, fmtTime, inputCls, selectCls, statusTone, useToast } from "../components/ui";

const orderStatus = (s: string) => ({
  pending_payment: "待付款", paid: "待发货", partially_shipped: "部分发货",
  shipped: "运输中", delivered: "已完成", cancelled: "已取消",
  partially_refunded: "部分退款", refunded: "已退款",
}[s] ?? s);

export function ShopOrdersPage() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [status, setStatus] = useState("");
  const [search, setSearch] = useState("");
  const [submittedSearch, setSubmittedSearch] = useState("");
  const [page, setPage] = useState(1);
  const pageSize = 50;
  const [detailId, setDetailId] = useState<string | null>(null);
  const [trackingId, setTrackingId] = useState<string | null>(null);
  const { data, isLoading, isError, refetch } = useQuery({
    queryKey: ["erp", "shop-orders", status, submittedSearch, page, pageSize],
    queryFn: () => erpApi(api).shopOrders({
      status: status || undefined, q: submittedSearch || undefined,
      page, page_size: pageSize,
    }),
    refetchInterval: 15_000,
    refetchIntervalInBackground: false,
  });
  const { data: detail } = useQuery({
    queryKey: ["erp", "shop-order", detailId],
    queryFn: () => erpApi(api).shopOrder(detailId!),
    enabled: !!detailId,
  });
  const { data: trackingDetail } = useQuery({
    queryKey: ["erp", "shop-tracking", trackingId],
    queryFn: () => erpApi(api).shopShipmentTracking(trackingId!),
    enabled: !!trackingId,
  });
  const err = (e: unknown, fallback: string) => toast.err(e instanceof ApiClientError ? e.message : fallback);
  const invalidate = () => qc.invalidateQueries({ queryKey: ["erp", "shop-orders"] });
  const refund = useMutation({
    mutationFn: (id: string) => erpApi(api).refundShopOrder(id),
    onSuccess: (r) => { invalidate(); toast.ok(r.restocked ? "已退款并回补库存" : "已退款"); },
    onError: (e) => err(e, "退款失败"),
  });

  async function exportOrders() {
    try {
      const response = await api.response("/v1/erp/shop/orders/export.csv", {
        query: {
          status: status || undefined,
          q: submittedSearch || undefined,
        },
      });
      const blob = await response.blob();
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url; link.download = "orders_export.csv"; link.click();
      URL.revokeObjectURL(url);
      toast.ok("订单已导出");
    } catch (e) { err(e, "导出失败"); }
  }

  const orders = data?.orders ?? [];
  const total = data?.total ?? data?.pagination.total ?? 0;
  return (
    <div className="space-y-4">
      <PageHeader title="商城订单" desc="订单查询、发货、物流和退款处理"
        actions={<Button variant="ghost" onClick={exportOrders}>导出当前筛选 CSV</Button>} />
      <Card bodyClass="p-4">
        <div className="flex flex-wrap items-center gap-3">
          <select className={selectCls} value={status} onChange={(e) => { setStatus(e.target.value); setPage(1); }}>
            <option value="">全部状态</option>
            {Object.entries({ pending_payment: "待付款", paid: "待发货", partially_shipped: "部分发货", shipped: "运输中", delivered: "已完成", cancelled: "已取消", partially_refunded: "部分退款", refunded: "已退款" }).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
          <input className={`${inputCls} max-w-xs`} value={search} placeholder="订单号 / 买家邮箱"
            onChange={(e) => setSearch(e.target.value)}
            onKeyDown={(e) => { if (e.key === "Enter") { setSubmittedSearch(search.trim()); setPage(1); } }} />
          <Button variant="ghost" onClick={() => { setSubmittedSearch(search.trim()); setPage(1); }}>搜索</Button>
          <Button variant="ghost" onClick={() => refetch()}>刷新</Button>
          <span className="ml-auto text-xs text-dim">共 {total} 条 · 第 {page} 页</span>
        </div>
      </Card>
      <Table<ShopOrder>
        rowKey={(o) => o.id}
        loading={isLoading}
        error={isError ? "订单加载失败" : null}
        onRetry={() => refetch()}
        empty="暂无商城订单"
        cols={[
          { key: "order_no", label: "订单号", render: (o) => <span className="font-medium">{o.order_no}</span> },
          { key: "buyer", label: "买家", render: (o) => o.buyer_email || "访客" },
          { key: "items", label: "商品", render: (o) => o.items.map((i) => `${i.product_name} ×${i.qty}`).join("、") || "—" },
          { key: "total", label: "金额", render: (o) => fmtMoney(o.total_cents, o.currency) },
          { key: "status", label: "状态", render: (o) => <Badge tone={statusTone(o.status)}>{orderStatus(o.status)}</Badge> },
          { key: "created", label: "下单时间", render: (o) => fmtTime(o.created_at) },
          { key: "op", label: "操作", render: (o) => <div className="flex gap-2">
            <Button variant="ghost" onClick={() => setDetailId(o.id)}>详情</Button>
             {o.status === "paid" && !(o.shipments ?? []).length && <Link className="rounded-md px-2 py-1 text-sm text-accent hover:bg-surface" to="/fulfillment">去打单</Link>}
            {/* 每个包裹一个轨迹入口；只给一个的话其余包裹的轨迹无从查看。 */}
            {(o.shipments ?? []).map((s, i, arr) => <Button key={s.id} variant="ghost" onClick={() => setTrackingId(s.id)}>{arr.length > 1 ? `轨迹${i + 1}` : "轨迹"}</Button>)}
            {/* 与后端 REFUNDABLE_STATUSES 对齐；partially_refunded 必须在内，
                否则第一次部分退款之后就再也点不出退款按钮。 */}
            {(["paid", "partially_shipped", "shipped", "delivered", "partially_refunded"] as string[]).includes(o.status) && <Button variant="ghost" onClick={() => { if (window.confirm(`确认退款 ${o.order_no}？`)) refund.mutate(o.id); }}>退款</Button>}
          </div> },
        ]}
        rows={orders}
      />
      <Pagination page={page} pageSize={pageSize} total={total} onPage={setPage} />
      <Modal open={!!detailId} onClose={() => setDetailId(null)} title={`订单详情 · ${detail?.order.order_no ?? ""}`} width="max-w-2xl">
        {detail?.order && <OrderDetail order={detail.order} />}
      </Modal>
      <Modal open={!!trackingId} onClose={() => setTrackingId(null)} title={`物流轨迹 · ${trackingDetail?.tracking_no ?? ""}`}>
        {trackingDetail && <div className="space-y-3 text-sm"><p><Badge tone={statusTone(trackingDetail.status)}>{trackingDetail.status}</Badge> · {trackingDetail.carrier || "—"}</p>{trackingDetail.events.length ? trackingDetail.events.map((event, index) => <div key={`${event.occurred_at}-${index}`} className="border-b border-border pb-2"><p>{fmtTime(event.occurred_at)} · {event.location || "—"}</p><p className="mt-1 text-dim">{event.description}</p></div>) : <p className="text-dim">暂无轨迹事件</p>}</div>}
      </Modal>
    </div>
  );
}

function OrderDetail({ order }: { order: ShopOrder }) {
  const address = order.address ?? {};
  return <div className="space-y-4 text-sm">
    <div className="grid grid-cols-2 gap-3 md:grid-cols-4">
      <div><p className="text-xs text-dim">状态</p><p className="mt-1"><Badge tone={statusTone(order.status)}>{orderStatus(order.status)}</Badge></p></div>
      <div><p className="text-xs text-dim">买家</p><p className="mt-1">{order.buyer_email || "访客"}</p></div>
      <div><p className="text-xs text-dim">下单时间</p><p className="mt-1">{fmtTime(order.created_at)}</p></div>
      <div><p className="text-xs text-dim">实付</p><p className="mt-1 font-semibold">{fmtMoney(order.total_cents, order.currency)}</p></div>
    </div>
    <div className="rounded-lg bg-surface p-3">{order.items.map((item) => <div key={item.id} className="flex justify-between border-b border-border py-2 last:border-0"><span>{item.product_name}{item.variant_label ? ` · ${item.variant_label}` : ""} ×{item.qty}{Object.entries(item.customization || {}).map(([key,value])=><span key={key} className="block text-sm text-muted">{item.sale_snapshot?.custom_fields?.find(f=>f.key===key)?.label || key}：{value}</span>)}{item.sale_snapshot?.production_days && <span className="block text-sm">制作承诺：{item.sale_snapshot.production_days} 天</span>}{item.sale_snapshot?.dispatch_by && <span className="block text-sm">最迟发货：{new Date(item.sale_snapshot.dispatch_by).toLocaleString()}</span>}</span><span>{fmtMoney(item.unit_price_cents, order.currency)}</span></div>)}</div>
    {order.subscription && <div className="rounded-lg border border-border p-3"><h4>订阅账单</h4><p>{order.subscription.status} · 当前周期截止 {new Date(order.subscription.period_end*1000).toLocaleString()} · {order.subscription.cancel_at_period_end?'到期停止续费':'自动续费'}</p><p className="text-xs text-dim">最近同步：{order.subscription.updated_at}</p>{order.subscription.invoices.map(i=><p key={i.id}>{i.id} · {fmtMoney(i.amount_paid,i.currency)} · 已退 {fmtMoney(i.refunded_cents,i.currency)} · {i.status}</p>)}</div>}
    <div className="grid gap-1 text-dim"><span>收件人：{address.name || "—"} {address.phone || ""}</span><span>地址：{[address.line1, address.line2, address.city, address.state, address.zip, address.country].filter(Boolean).join(", ") || "—"}</span></div>
    {(order.shipments ?? []).map(s => <div key={s.id} className="rounded-lg bg-surface p-3">物流：{s.carrier || "—"} · {s.tracking_no || "—"} · {s.status}</div>)}
  </div>;
}
