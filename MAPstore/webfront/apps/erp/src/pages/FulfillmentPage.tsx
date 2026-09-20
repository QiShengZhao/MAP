import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { ApiClientError, Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi, type BatchDetail, type BatchRow, type CarrierAvailability, type CarrierRow, type FOrder } from "../api";
import { Badge, Card, Modal, PageHeader, Table, fmtMoney, fmtTime, statusTone, useToast } from "../components/ui";
import { trackEvent } from "../lib/analytics";

export function FulfillmentPage() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [picks, setPicks] = useState<Set<string>>(new Set());
  const [orderCarrier, setOrderCarrier] = useState<Record<string, string>>({});
  const [batchId, setBatchId] = useState<string | null>(null);
  const [tracking, setTracking] = useState<Record<string, string>>({});
  const [printBatch, setPrintBatch] = useState<BatchDetail | null>(null);

  const { data: orders, isLoading: oLoading, error: oError, refetch: refetchOrders } = useQuery({
    queryKey: ["erp", "f-orders"], queryFn: () => erpApi(api).fulfillmentOrders(),
    refetchInterval: 15_000, refetchIntervalInBackground: false,
  });
  const { data: batches, isLoading: bLoading, refetch } = useQuery({
    queryKey: ["erp", "batches"], queryFn: () => erpApi(api).batches(),
    refetchInterval: 15_000, refetchIntervalInBackground: false,
  });
  const { data: carriersRes } = useQuery({ queryKey: ["erp", "carriers"], queryFn: () => erpApi(api).carriers() });
  const { data: availabilityRes } = useQuery({
    queryKey: ["erp", "carrier-availability"], queryFn: () => erpApi(api).carrierAvailability(),
    refetchInterval: 30_000, refetchIntervalInBackground: false,
  });
  const { data: yunReadiness, isError: yunReadinessError, isFetching: yunReadinessFetching, refetch: refetchYunReadiness } = useQuery({
    queryKey: ["erp", "yunexpress-readiness"], queryFn: () => erpApi(api).yunexpressReadiness(),
    refetchInterval: 30_000, refetchIntervalInBackground: false,
  });
  const { data: yunProductsRes, isFetching: yunProductsFetching } = useQuery({
    queryKey: ["erp", "yunexpress-products"], queryFn: () => erpApi(api).yunexpressProducts(),
    enabled: (carriersRes?.carriers ?? []).some((c) => ["yuntu", "yunexpress"].includes(c.api_type)),
    refetchInterval: 60_000, refetchIntervalInBackground: false,
  });
  const { data: detail, refetch: refetchDetail } = useQuery({
    queryKey: ["erp", "batch", batchId],
    queryFn: () => erpApi(api).batchDetail(batchId!),
    enabled: !!batchId,
    refetchInterval: 15_000,
    refetchIntervalInBackground: false,
  });

  const carriers = (carriersRes?.carriers ?? []).filter((c) => c.is_active) as CarrierRow[];
  const availability = (availabilityRes?.carriers ?? []) as CarrierAvailability[];
  const yunProducts = yunProductsRes?.products ?? [];
  const defaultCarrier = carriers[0]?.id ?? "";
  const carrierReadiness = (carrierId: string) => availability.find((item) => item.id === carrierId);
  const carrierConfig = (carrierId: string): Record<string, unknown> => {
    const raw = carriers.find((carrier) => carrier.id === carrierId)?.config;
    if (raw && typeof raw === "object") return raw;
    try { return raw ? JSON.parse(raw) as Record<string, unknown> : {}; } catch { return {}; }
  };
  const canAutoBook = (order: { carrier: string }) => {
    const carrier = carrierReadiness(order.carrier);
    if (carrier?.api_type !== "yunexpress" || !yunReadiness?.ok || !carrier.auto_book || !carrier.booking_ready || !carrier.eligible) return false;
    const serviceCode = String(carrierConfig(order.carrier).service_code ?? carrierConfig(order.carrier).service_product_code ?? "").trim();
    return !!serviceCode && yunProducts.some((product) => product.code === serviceCode);
  };
  const autoBookReason = (order: { carrier: string }) => {
    const carrier = carrierReadiness(order.carrier);
    if (carrier?.api_type !== "yunexpress") return "";
    if (!carrier.auto_book) return "云途自动下单未启用";
    if (!yunReadiness?.ok) return yunReadiness?.status || "云途沙盒连接未就绪";
    if (!carrier.booking_ready || !carrier.eligible) return carrier.reason || "云途服务端门禁未通过";
    const config = carrierConfig(order.carrier);
    const serviceCode = String(config.service_code ?? config.service_product_code ?? "").trim();
    if (!serviceCode) return "未绑定云途服务产品（缺少 service_code）";
    if (yunProductsFetching) return "正在读取云途服务产品";
    if (yunProducts.length === 0) return "云途服务产品为 0，不能自动下单";
    if (!yunProducts.some((product) => product.code === serviceCode)) return `服务产品 ${serviceCode} 未在云途目录中绑定`;
    return "";
  };

  const invalidate = () => qc.invalidateQueries({ queryKey: ["erp"] });
  const createBatch = useMutation({
    mutationFn: () => erpApi(api).createBatch({
      items: [...picks].map((oid) => ({ order_id: oid, carrier: orderCarrier[oid] || defaultCarrier })),
    }),
    onSuccess: (r) => {
      invalidate();
      toast.ok(`批次已创建（${r.order_count} 单${[...new Set([...picks].map((o) => orderCarrier[o] || defaultCarrier))].length > 1 ? "，含多家物流商" : ""}）`);
      setPicks(new Set()); setOrderCarrier({});
    },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "创建失败"),
  });
  const ship = useMutation({
    mutationFn: () => erpApi(api).shipBatch(batchId!, shipmentTracking),
    onSuccess: (r) => {
      invalidate(); refetchDetail();
      const message = r.status === "processing"
        ? `发货请求已入队（${r.queued ?? 0} 单），等待承运商回执`
        : r.status === "shipped" ? `已确认发货 ${r.shipped} 单` : `发货状态：${r.status}`;
      toast.ok(message); setBatchId(null); setTracking({});
      trackEvent(api, "ship", { shipped: r.shipped, queued: r.queued ?? 0, status: r.status });
    },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "发货失败"),
  });
  const yunexpressBook = useMutation({
    mutationFn: () => erpApi(api).yunexpressBookBatch(batchId!),
    onSuccess: (r) => {
      invalidate(); refetchDetail();
      setTracking((current) => ({ ...current, ...(r.tracking_numbers ?? {}) }));
      const message = r.status === "booked"
        ? `云途已创建 ${r.booked ?? 0} 个运单，尚未发货；核验面单后请确认交运`
        : `云途下单状态：${r.status}`;
      toast.ok(message);
      trackEvent(api, "yunexpress_book", { booked: r.booked ?? 0, status: r.status });
    },
    onError: (e) => {
      // A later provider write can fail after an earlier label was committed.
      // Re-read immediately so the operator sees the retained
      // booking_partial/booking_failed state instead of an old draft view.
      invalidate();
      void refetchDetail();
      toast.err(e instanceof ApiClientError ? e.message : "云途下单失败，已保留可恢复的下单状态；订单未进入已发货状态");
    },
  });
  const cancelBatch = useMutation({
    mutationFn: (id: string) => erpApi(api).cancelBatch(id),
    onSuccess: () => { invalidate(); toast.ok("批次已取消，订单回到待打单池"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "取消失败"),
  });

  const pending = (orders?.orders ?? []) as FOrder[];
  const batchList = (batches?.batches ?? []) as BatchRow[];
  const detailOrders = detail?.orders ?? [];
  const trackingFor = (order: typeof detailOrders[number]) =>
    (tracking[order.order_id] ?? order.tracking_no ?? "").trim();
  const shipmentTracking = Object.fromEntries(
    detailOrders.map((order) => [order.order_id, trackingFor(order)]));
  const hasMissingManualTracking = detailOrders.some((o) => !canAutoBook(o) && !trackingFor(o));
  const autoBookCount = detailOrders.filter(canAutoBook).length;
  const canAutoBookBatch = detailOrders.length > 0 && autoBookCount === detailOrders.length;
  const hasCarrierTracking = detailOrders.length > 0 && detailOrders.every((o) => !!trackingFor(o));
  const needsYunBooking = canAutoBookBatch && !hasCarrierTracking;
  const toggle = (id: string) => {
    const n = new Set(picks);
    n.has(id) ? n.delete(id) : n.add(id);
    setPicks(n);
  };
  const setOC = (oid: string, cid: string) => setOrderCarrier({ ...orderCarrier, [oid]: cid });
  const addr = (a: Record<string, string>) => [a?.name, a?.line1, a?.line2, a?.city, a?.postal_code, a?.country].filter(Boolean).join(" · ");

  return (
    <div className="space-y-4">
      <PageHeader title="打单发货" desc="已支付订单 → 选物流商 → 打单批次 → 面单打印 → 填运单号发货"
        actions={<Link to="/fulfillment-pda" className="inline-flex min-h-[48px] items-center rounded-lg bg-accent px-4 text-sm font-medium text-white hover:bg-accent/90">打开 PDA 模式</Link>} />

      {yunReadinessError && (
        <section className="rounded-xl border border-err/30 bg-err/5 p-4" role="alert" aria-labelledby="fulfillment-provider-readiness-title" data-testid="fulfillment-provider-readiness-error">
          <div className="flex flex-wrap items-start justify-between gap-4">
            <div className="min-w-0">
              <div className="flex flex-wrap items-center gap-2">
                <h2 id="fulfillment-provider-readiness-title" className="text-sm font-semibold">云途承运商状态暂不可用</h2>
                <Badge tone="err">未就绪</Badge>
              </div>
              <p className="mt-1 text-sm text-text">系统无法确认云途自动下单是否可用，暂不允许把它当作已就绪。手动承运商和真实订单数据仍可单独查看。</p>
              <p className="mt-1 text-xs text-dim">这不是“暂无待发货订单”：下方只有在订单接口真实返回空列表时才会显示空订单状态。</p>
            </div>
            <div className="flex shrink-0 flex-wrap gap-2">
              <Button variant="ghost" onClick={() => void refetchYunReadiness()} disabled={yunReadinessFetching}>
                {yunReadinessFetching ? "检查中…" : "重试状态检查"}
              </Button>
              <Link to="/logistics?tab=carriers" className="inline-flex min-h-[40px] items-center rounded-lg border border-border bg-panel px-3 text-sm font-medium text-accent hover:border-accent/50">
                检查承运商配置
              </Link>
            </div>
          </div>
        </section>
      )}

      <Card title="待发货订单" desc={`本店铺商品产生的已支付订单 · 已选 ${picks.size} 单`}>
        <div className="mb-3 flex items-center gap-2">
          <span className="text-xs text-dim">
            已选订单可分别指定物流商，默认：{carriers.find((c) => c.id === defaultCarrier)?.name ?? "无"}
            {carriers.length === 0 && "（请先在「物流承运商」添加）"}
          </span>
          <Button disabled={picks.size === 0} onClick={() => createBatch.mutate()}>创建打单批次</Button>
        </div>
        <Table<FOrder>
          rowKey={(o) => o.id}
          cols={[
            { key: "pick", label: "", width: "40px", render: (o) => (
              <input type="checkbox" checked={picks.has(o.id)} onChange={() => toggle(o.id)} />) },
            { key: "order_no", label: "订单号", render: (o) => <span className="font-medium">{o.order_no}</span> },
            { key: "items", label: "商品", render: (o) => <span className="text-dim">{o.items.map((i) => `${i.product_name}×${i.qty}`).join("、")}</span> },
            { key: "total", label: "金额", render: (o) => fmtMoney(o.total_cents, o.currency) },
            { key: "addr", label: "收货地址", render: (o) => <span className="text-dim">{addr(o.address)}</span> },
            { key: "carrier", label: "物流商", render: (o) => (
              <select className="max-w-[140px] rounded-md border border-border bg-panel px-2 py-1 text-sm outline-none focus:border-accent"
                value={orderCarrier[o.id] || defaultCarrier}
                onChange={(e) => setOC(o.id, e.target.value)}
                disabled={carriers.length === 0}>
                {carriers.length === 0
                  ? <option>无承运商</option>
                  : carriers.map((c) => <option key={c.id} value={c.id}>{c.name}</option>)}
              </select>
            ) },
            { key: "created", label: "下单时间", render: (o) => fmtTime(o.created_at) },
          ]}
          rows={pending}
          loading={oLoading}
          error={oError ? oError instanceof ApiClientError ? oError.message : "待发货订单加载失败，请重试" : null}
          onRetry={() => void refetchOrders()}
          empty="暂无待发货订单"
        />
      </Card>

      <Card title="打单批次">
        <Table<BatchRow>
          rowKey={(b) => b.id}
          cols={[
            { key: "name", label: "批次", render: (b) => <span className="font-medium">{b.name}</span> },
            { key: "carrier", label: "物流商", render: (b) => b.carrier_name || "—" },
            { key: "count", label: "订单数", render: (b) => b.order_count },
            { key: "printed", label: "已打", render: (b) => b.print_count },
            { key: "status", label: "状态", render: (b) => <Badge tone={statusTone(b.status)}>{b.status}</Badge> },
            { key: "booking", label: "承运商回执", render: (b) => b.booking_status ? <span className="inline-flex items-center gap-1"><Badge tone={statusTone(b.booking_status)}>{b.booking_status}</Badge>{b.booking_status !== "succeeded" && <span className="text-xs text-dim">已建 {b.booked_count ?? 0} · 失败 {b.booking_failed_count ?? 0} · 待恢复 {b.booking_pending_count ?? 0}</span>}</span> : <span className="text-dim">—</span> },
            { key: "tracking", label: "轨迹", render: (b) => b.tracking_status || "—" },
            { key: "created", label: "创建时间", render: (b) => fmtTime(b.created_at) },
            { key: "op", label: "操作", render: (b) => (
              <div className="flex flex-wrap gap-2">
                <Button variant="ghost" onClick={() => { setBatchId(b.id); setTracking({}); }}>查看/发货</Button>
                {b.status !== "shipped" && (
                  <Button variant="ghost" onClick={() => erpApi(api).batchDetail(b.id).then(setPrintBatch)}>打印面单</Button>
                )}
                {["draft", "pending", "printed", "booked", "booking_partial", "booking_failed"].includes(b.status) && (
                  <Button variant="ghost" onClick={() => cancelBatch.mutate(b.id)}>取消</Button>
                )}
              </div>
            ) },
          ]}
          rows={batchList}
          loading={bLoading}
          onRetry={() => refetch()}
          empty="暂无批次"
        />
      </Card>

      <Modal open={!!batchId && !!detail} onClose={() => setBatchId(null)}
        title={`批次发货 · ${detail?.batch.name ?? ""}`} width="max-w-2xl">
        <p className="mb-3 text-xs text-dim">先创建或填写真实运单号。云途建单只生成运单和面单，仍可取消；确认包裹交给承运商后再提交发货，届时才会扣减库存并更新订单运单。</p>
        {detail?.batch.booking_status === "partial" && (
          <p className="mb-3 rounded-lg border border-yellow-500/30 bg-yellow-500/10 px-3 py-2 text-xs text-yellow-700">部分云途面单已真实创建并已保留。请重试云途下单恢复失败订单，或取消整个批次；在全部面单可核验前不能确认交运。</p>
        )}
        {detail?.batch.booking_status === "failed" && (
          <p className="mb-3 rounded-lg border border-err/30 bg-err/5 px-3 py-2 text-xs text-err">云途建单失败状态已保留，尚未创建可确认交运的面单。请重试或取消批次。</p>
        )}
        <div className="space-y-3">
          {detailOrders.map((o) => (
            <div key={o.order_id} className="rounded-lg border border-border bg-surface p-3">
              <div className="mb-1 flex items-center justify-between">
                <b className="text-sm">{o.order_no}</b>
                <span className="flex items-center gap-2 text-xs text-dim">
                  {o.carrier_name || "—"}
                  {canAutoBook(o) ? <Badge tone="accent">云途自动下单</Badge> : <Badge tone="neutral">手动运单</Badge>}
                </span>
              </div>
              <p className="mb-1 text-xs text-dim">📍 {addr(o.address)}</p>
              <p className="mb-2 text-xs text-dim">{o.items.map((i) => `${i.product_name}×${i.qty}`).join("、")}</p>
              <input value={tracking[o.order_id] ?? o.tracking_no ?? ""}
                onChange={(e) => setTracking({ ...tracking, [o.order_id]: e.target.value })}
                className="w-full rounded-md border border-border bg-panel px-3 py-1.5 text-sm outline-none focus:border-accent"
                placeholder={o.tracking_no ? "已取得承运商运单号；核验后确认交运" : canAutoBook(o) ? "可留空：云途将创建运单并返回面单" : `运单号（${o.order_no}）`} />
              {autoBookReason(o) && <p className="mt-1 text-xs text-dim">自动下单不可用：{autoBookReason(o)}；请填写真实承运商运单号。</p>}
              {o.booking_status && <p className="mt-1 text-xs text-dim">下单：{o.booking_status}</p>}
              {o.label_url && <a className="mt-1 inline-block text-xs text-accent" href={o.label_url} target="_blank" rel="noreferrer">打开云途面单</a>}
              {o.tracking_status && <p className="mt-1 text-xs text-dim">轨迹：{o.tracking_status}{o.tracking_events?.length ? ` · ${o.tracking_events.length} 条事件` : ""}</p>}
            </div>
          ))}
        </div>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="ghost" onClick={() => setBatchId(null)}>关闭</Button>
          <Button disabled={detailOrders.length === 0 || (!needsYunBooking && (hasMissingManualTracking || !hasCarrierTracking)) || ship.isPending || yunexpressBook.isPending || yunProductsFetching} onClick={() => needsYunBooking ? yunexpressBook.mutate() : ship.mutate()}>
            {needsYunBooking
              ? `${["partial", "failed"].includes(detail?.batch.booking_status ?? "") ? "重试云途下单" : "云途创建运单"}（${detailOrders.length} 单）`
              : `确认交运（${detailOrders.length} 单）`}
          </Button>
        </div>
      </Modal>

      {printBatch && (
        <div className="fixed inset-0 z-40 overflow-y-auto bg-bg p-8" id="print-area">
          <div className="mx-auto max-w-3xl">
            <div className="mb-4 flex justify-end gap-2 print:hidden">
              <Button variant="ghost" onClick={() => setPrintBatch(null)}>返回</Button>
              <Button onClick={() => window.print()}>🖨 打印面单</Button>
            </div>
            <h1 className="mb-1 text-lg font-semibold">发货面单 · {printBatch.batch.name}</h1>
            <p className="mb-4 text-sm text-dim">物流商：{printBatch.batch.carrier_name || "—"} · 共 {printBatch.orders.length} 单</p>
            {printBatch.orders.map((o) => (
              <div key={o.order_id} className="mb-4 break-inside-avoid rounded-lg border border-border bg-white p-4 text-black">
                <div className="mb-2 flex items-center justify-between border-b border-gray-300 pb-2">
                  <b className="text-sm">{o.order_no}</b>
                  <span className="text-xs text-gray-500">{o.carrier_name || "—"}</span>
                </div>
                <p className="text-xs leading-relaxed text-gray-700">
                  {o.address?.name}<br />
                  {o.address?.line1}{o.address?.line2 ? `, ${o.address.line2}` : ""}<br />
                  {o.address?.city} {o.address?.postal_code} {o.address?.country}
                </p>
                <p className="mt-2 text-xs text-gray-700">{o.items.map((i) => `${i.product_name} ×${i.qty}`).join("；")}</p>
                {o.tracking_no && <p className="mt-2 text-xs text-gray-700">运单号：{o.tracking_no}</p>}
                {o.label_url && <a className="mt-1 inline-block text-xs text-blue-700 print:hidden" href={o.label_url} target="_blank" rel="noreferrer">打开承运商面单</a>}
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
