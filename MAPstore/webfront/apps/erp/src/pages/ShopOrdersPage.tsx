import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { ApiClientError, Button } from "@shop/shared";
import { Download, RefreshCw, RotateCcw, Search } from "lucide-react";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi, type ShopOrder } from "../api";
import { Badge, Card, ErrorBox, Loading, Modal, PageHeader, Pagination, Table, fmtMoney, fmtTime, inputCls, selectCls, statusTone, useToast } from "../components/ui";

const orderStatuses: Record<string, string> = {
  pending_payment: "待付款", paid: "待发货", partially_shipped: "部分发货",
  shipped: "运输中", delivered: "已完成", cancelled: "已取消",
  partially_refunded: "部分退款", refunded: "已退款",
};
const orderStatus = (s: string) => orderStatuses[s] ?? s;

export function ShopOrdersPage() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [status, setStatus] = useState("");
  const [search, setSearch] = useState("");
  const [submittedSearch, setSubmittedSearch] = useState("");
  const searchRef = useRef<HTMLInputElement>(null);
  const [page, setPage] = useState(1);
  const pageSize = 50;
  const [detailId, setDetailId] = useState<string | null>(null);
  const [trackingId, setTrackingId] = useState<string | null>(null);
  const { data, isLoading, isFetching, isError, refetch, dataUpdatedAt } = useQuery({
    queryKey: ["erp", "shop-orders", status, submittedSearch, page, pageSize],
    queryFn: () => erpApi(api).shopOrders({
      status: status || undefined, q: submittedSearch || undefined,
      page, page_size: pageSize,
    }),
    refetchInterval: 15_000,
    refetchIntervalInBackground: false,
  });
  const { data: detail, isError: detailError, refetch: retryDetail } = useQuery({
    queryKey: ["erp", "shop-order", detailId],
    queryFn: () => erpApi(api).shopOrder(detailId!),
    enabled: !!detailId,
  });
  const { data: trackingDetail, isError: trackingError, refetch: retryTracking } = useQuery({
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
  const hasFilters = Boolean(status || submittedSearch);
  const searchPending = search.trim() !== submittedSearch;
  const resetFilters = () => {
    setStatus("");
    setSearch("");
    setSubmittedSearch("");
    setPage(1);
    searchRef.current?.focus();
  };
  return (
    <div className="space-y-4">
      <PageHeader title="商城订单" desc="查看订单详情、处理发货和退款，跟踪包裹。"
        actions={<div className="flex flex-wrap items-center justify-end gap-2">
          <span className="mr-1 text-xs text-dim">每 15 秒同步{dataUpdatedAt ? ` · ${new Date(dataUpdatedAt).toLocaleTimeString()}` : ""}</span>
          <Button variant="ghost" disabled={isFetching} onClick={() => refetch()}>
            <RefreshCw aria-hidden size={15} className={isFetching ? "motion-safe:animate-spin" : ""} />刷新
          </Button>
          <Button variant="ghost" onClick={exportOrders} disabled={searchPending}>
            <Download aria-hidden size={15} />导出当前筛选 CSV
          </Button>
        </div>} />
      <Card bodyClass="p-4">
        <form role="search" aria-label="筛选订单" className="flex items-center gap-3"
          onSubmit={event => { event.preventDefault(); setSubmittedSearch(search.trim()); setPage(1); }}>
          <select aria-label="订单状态" className={`${selectCls} min-w-28`} value={status} onChange={(e) => { setStatus(e.target.value); setPage(1); }}>
            <option value="">全部状态</option>
            {Object.entries(orderStatuses).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
          <input ref={searchRef} type="search" aria-label="订单号或买家邮箱" className={`${inputCls} min-w-0 max-w-md flex-1`}
            value={search} placeholder="订单号 / 买家邮箱" onChange={e => setSearch(e.target.value)} />
          <Button type="submit"><Search aria-hidden size={15} />搜索</Button>
          <Button type="button" variant="ghost" onClick={resetFilters} disabled={!hasFilters && !search}>
            <RotateCcw aria-hidden size={15} />重置
          </Button>
          <span role="status" className="ml-auto whitespace-nowrap text-sm text-dim">
            {data && !isError && <>共 <b className="tnum font-semibold text-text">{total}</b> 条 · 第 {page} 页</>}
          </span>
        </form>
        {searchPending && <p className="mt-2 break-words text-xs text-dim" role="status">
          当前{!submittedSearch ? "未按关键词筛选" : <>关键词为「<bdi>{submittedSearch}</bdi>」</>}，按回车应用新搜索后即可导出。
        </p>}
      </Card>
      <Table<ShopOrder>
        rowKey={(o) => o.id}
        loading={isLoading}
        error={isError ? "订单加载失败" : null}
        onRetry={() => refetch()}
        empty={hasFilters ? "没有匹配的订单，请修改或重置筛选条件" : "暂无商城订单，买家下单后会在这里显示"}
        cols={[
          { key: "order_no", label: "订单号 / 下单时间", className: "tnum min-w-36 max-w-60 xl:min-w-44", render: (o) => <>
            <span className="break-all font-medium">{o.order_no}</span>
            <time className="mt-1 block text-xs text-dim" dateTime={o.created_at}>{fmtTime(o.created_at)}</time>
          </> },
          { key: "buyer", label: "买家", className: "min-w-28 max-w-60 xl:min-w-32 [overflow-wrap:anywhere]", render: (o) => o.buyer_email || "访客" },
          { key: "items", label: "商品", className: "min-w-28 max-w-xs xl:min-w-40", render: (o) => {
            const items = o.items.map(i => `${i.product_name} ×${i.qty}`).join("、") || "—";
            return <span className="line-clamp-2 [overflow-wrap:anywhere]" title={items}>{items}</span>;
          } },
          { key: "total", label: "金额", className: "tnum whitespace-nowrap font-medium", render: (o) => fmtMoney(o.total_cents, o.currency) },
          { key: "status", label: "状态", className: "whitespace-nowrap", render: (o) =>
            <Badge tone={o.status === "pending_payment" ? "warn" : statusTone(o.status)}>{orderStatus(o.status)}</Badge> },
          { key: "op", label: "操作", className: "sticky right-0 w-36 bg-panel xl:w-44 shadow-[-1px_0_0_#e3e9f1]", render: (o) =>
          <div className="flex min-w-32 flex-wrap items-center gap-x-2 xl:min-w-36 xl:gap-x-3 gap-y-1 text-accent">
            <button className="py-1 font-medium hover:underline" onClick={() => setDetailId(o.id)}>详情</button>
            {o.status === "paid" && !(o.shipments ?? []).length && <Link className="py-1 hover:underline" to="/logistics?tab=fulfillment">去打单</Link>}
            {/* 每个包裹一个轨迹入口；只给一个的话其余包裹的轨迹无从查看。 */}
            {(o.shipments ?? []).map((s, i, arr) => <button key={s.id} className="py-1 hover:underline" onClick={() => setTrackingId(s.id)}>{arr.length > 1 ? `轨迹${i + 1}` : "轨迹"}</button>)}
            {/* 与后端 REFUNDABLE_STATUSES 对齐；partially_refunded 必须在内，
                否则第一次部分退款之后就再也点不出退款按钮。 */}
            {["paid", "partially_shipped", "shipped", "delivered", "partially_refunded"].includes(o.status) &&
              <button className="py-1 text-err hover:underline disabled:opacity-50" disabled={refund.isPending}
                onClick={() => { if (window.confirm(`确认退款 ${o.order_no}？`)) refund.mutate(o.id); }}>退款</button>}
          </div> },
        ]}
        rows={orders}
      />
      <Pagination page={page} pageSize={pageSize} total={total} onPage={setPage} />
      <Modal open={!!detailId} onClose={() => setDetailId(null)} title={detail?.order ? `订单详情 · ${detail.order.order_no}` : "订单详情"} width="max-w-2xl">
        {detailError ? <ErrorBox msg="订单详情加载失败" onRetry={() => retryDetail()} />
          : detail?.order ? <OrderDetail order={detail.order} /> : <Loading label="正在加载订单详情…" />}
      </Modal>
      <Modal open={!!trackingId} onClose={() => setTrackingId(null)} title={trackingDetail?.tracking_no ? `物流轨迹 · ${trackingDetail.tracking_no}` : "物流轨迹"}>
        {trackingError ? <ErrorBox msg="物流轨迹加载失败" onRetry={() => retryTracking()} />
          : !trackingDetail ? <Loading label="正在加载物流轨迹…" /> : (
          <div className="space-y-3 break-words text-sm">
            <p><Badge tone={statusTone(trackingDetail.status)}>{trackingDetail.status}</Badge> · {trackingDetail.carrier || "—"}</p>
            {trackingDetail.events.length ? trackingDetail.events.map((event, index) => (
              <div key={`${event.occurred_at}-${index}`} className="border-b border-border pb-2">
                <p>{fmtTime(event.occurred_at)} · {event.location || "—"}</p>
                <p className="mt-1 text-dim">{event.description}</p>
              </div>
            )) : <p className="text-dim">暂无轨迹事件</p>}
          </div>
        )}
      </Modal>
    </div>
  );
}

function OrderDetail({ order }: { order: ShopOrder }) {
  const address = order.address ?? {};
  return <div className="space-y-4 break-words text-sm">
    <div className="grid grid-cols-2 gap-4 rounded-xl border border-border p-4">
      <div><p className="text-xs text-dim">状态</p><p className="mt-1"><Badge tone={statusTone(order.status)}>{orderStatus(order.status)}</Badge></p></div>
      <div><p className="text-xs text-dim">买家</p><p className="mt-1">{order.buyer_email || "访客"}</p></div>
      <div><p className="text-xs text-dim">下单时间</p><p className="mt-1">{fmtTime(order.created_at)}</p></div>
      <div><p className="text-xs text-dim">订单金额</p><p className="mt-1 font-semibold">{fmtMoney(order.total_cents, order.currency)}</p></div>
    </div>
    <div className="rounded-lg bg-surface p-3">{order.items.map((item) => <div key={item.id} className="flex justify-between border-b border-border py-2 last:border-0"><span>{item.product_name}{item.variant_label ? ` · ${item.variant_label}` : ""} ×{item.qty}{Object.entries(item.customization || {}).map(([key,value])=><span key={key} className="block text-sm text-muted">{item.sale_snapshot?.custom_fields?.find(f=>f.key===key)?.label || key}：{value}</span>)}{item.sale_snapshot?.production_days && <span className="block text-sm">制作承诺：{item.sale_snapshot.production_days} 天</span>}{item.sale_snapshot?.dispatch_by && <span className="block text-sm">最迟发货：{new Date(item.sale_snapshot.dispatch_by).toLocaleString()}</span>}</span><span className="shrink-0">单价 {fmtMoney(item.unit_price_cents, order.currency)}</span></div>)}</div>
    {order.subscription && <div className="rounded-lg border border-border p-3"><h4>订阅账单</h4><p>{order.subscription.status} · 当前周期截止 {new Date(order.subscription.period_end*1000).toLocaleString()} · {order.subscription.cancel_at_period_end?'到期停止续费':'自动续费'}</p><p className="text-xs text-dim">最近同步：{order.subscription.updated_at}</p>{order.subscription.invoices.map(i=><p key={i.id}>{i.id} · {fmtMoney(i.amount_paid,i.currency)} · 已退 {fmtMoney(i.refunded_cents,i.currency)} · {i.status}</p>)}</div>}
    <div className="grid gap-1 text-dim"><span>收件人：{address.name || "—"} {address.phone || ""}</span><span>地址：{[address.line1, address.line2, address.city, address.state, address.zip, address.country].filter(Boolean).join(", ") || "—"}</span></div>
    {(order.shipments ?? []).map(s => <div key={s.id} className="rounded-lg bg-surface p-3">物流：{s.carrier || "—"} · {s.tracking_no || "—"} · {s.status}</div>)}
  </div>;
}
