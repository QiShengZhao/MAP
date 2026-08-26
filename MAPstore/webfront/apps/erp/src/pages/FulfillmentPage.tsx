import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, useAuth } from "@map/shared";
import { erpApi, type BatchDetail, type BatchRow, type CarrierRow, type FOrder } from "../api";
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

  const { data: orders, isLoading: oLoading } = useQuery({
    queryKey: ["erp", "f-orders"], queryFn: () => erpApi(api).fulfillmentOrders(),
    refetchInterval: 15_000, refetchIntervalInBackground: false,
  });
  const { data: batches, isLoading: bLoading, refetch } = useQuery({
    queryKey: ["erp", "batches"], queryFn: () => erpApi(api).batches(),
    refetchInterval: 15_000, refetchIntervalInBackground: false,
  });
  const { data: carriersRes } = useQuery({ queryKey: ["erp", "carriers"], queryFn: () => erpApi(api).carriers() });
  const { data: detail, refetch: refetchDetail } = useQuery({
    queryKey: ["erp", "batch", batchId],
    queryFn: () => erpApi(api).batchDetail(batchId!),
    enabled: !!batchId,
    refetchInterval: 15_000,
    refetchIntervalInBackground: false,
  });

  const carriers = (carriersRes?.carriers ?? []).filter((c) => c.is_active) as CarrierRow[];
  const defaultCarrier = carriers[0]?.id ?? "";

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
    mutationFn: () => erpApi(api).shipBatch(batchId!, tracking),
    onSuccess: (r) => { invalidate(); refetchDetail(); toast.ok(r.status === "processing" ? `发货请求已入队（${r.queued ?? 0} 单），处理中` : `已发货 ${r.shipped} 单`); setBatchId(null); setTracking({}); trackEvent(api, "ship", { shipped: r.shipped, queued: r.queued ?? 0 }); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "发货失败"),
  });
  const cancelBatch = useMutation({
    mutationFn: (id: string) => erpApi(api).cancelBatch(id),
    onSuccess: () => { invalidate(); toast.ok("批次已取消，订单回到待打单池"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "取消失败"),
  });

  const pending = (orders?.orders ?? []) as FOrder[];
  const batchList = (batches?.batches ?? []) as BatchRow[];
  const detailOrders = detail?.orders ?? [];
  const toggle = (id: string) => {
    const n = new Set(picks);
    n.has(id) ? n.delete(id) : n.add(id);
    setPicks(n);
  };
  const setOC = (oid: string, cid: string) => setOrderCarrier({ ...orderCarrier, [oid]: cid });
  const addr = (a: Record<string, string>) => [a?.name, a?.line1, a?.line2, a?.city, a?.postal_code, a?.country].filter(Boolean).join(" · ");

  return (
    <div className="space-y-4">
      <PageHeader title="打单发货" desc="已支付订单 → 选物流商 → 打单批次 → 面单打印 → 填运单号发货" />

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
            { key: "created", label: "创建时间", render: (b) => fmtTime(b.created_at) },
            { key: "op", label: "操作", render: (b) => (
              <div className="flex flex-wrap gap-2">
                <Button variant="ghost" onClick={() => { setBatchId(b.id); setTracking({}); }}>查看/发货</Button>
                {b.status !== "shipped" && (
                  <Button variant="ghost" onClick={() => erpApi(api).batchDetail(b.id).then(setPrintBatch)}>打印面单</Button>
                )}
                {b.status !== "shipped" && (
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
        <p className="mb-3 text-xs text-dim">为每笔订单填写运单号，提交后进入可靠发货队列；库存扣减与订单运单会在处理完成后更新。</p>
        <div className="space-y-3">
          {detailOrders.map((o) => (
            <div key={o.order_id} className="rounded-lg border border-border bg-surface p-3">
              <div className="mb-1 flex items-center justify-between">
                <b className="text-sm">{o.order_no}</b>
                <span className="text-xs text-dim">{o.carrier_name || "—"}</span>
              </div>
              <p className="mb-1 text-xs text-dim">📍 {addr(o.address)}</p>
              <p className="mb-2 text-xs text-dim">{o.items.map((i) => `${i.product_name}×${i.qty}`).join("、")}</p>
              <input value={tracking[o.order_id] ?? ""}
                onChange={(e) => setTracking({ ...tracking, [o.order_id]: e.target.value })}
                className="w-full rounded-md border border-border bg-panel px-3 py-1.5 text-sm outline-none focus:border-accent"
                placeholder={`运单号（${o.order_no}）`} />
            </div>
          ))}
        </div>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="ghost" onClick={() => setBatchId(null)}>关闭</Button>
          <Button disabled={Object.keys(tracking).length === 0} onClick={() => ship.mutate()}>
            标记发货（{Object.keys(tracking).length} 单）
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
              </div>
            ))}
          </div>
        </div>
      )}
    </div>
  );
}
