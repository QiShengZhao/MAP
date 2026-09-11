import { useEffect, useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi, type BatchDetail, type BatchRow, type CarrierRow, type FOrder } from "../api";
import { Badge, Card, Empty, ErrorBox, Loading, PageHeader, fmtMoney, fmtTime, statusTone, useToast } from "../components/ui";

const genericError = "数据加载失败，请检查网络或权限后重试";

function addressText(address: Record<string, string>) {
  return [address?.name, address?.line1, address?.line2, address?.city, address?.postal_code, address?.country]
    .filter(Boolean)
    .join(" · ");
}

/**
 * PDA view for the existing fulfillment authority. Scanner input only selects
 * server-returned orders; create/ship remain the only business mutations and
 * are disabled while offline or while the local safety checks are incomplete.
 */
export function FulfillmentPdaPage() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const scanRef = useRef<HTMLInputElement>(null);
  const packScanRef = useRef<HTMLInputElement>(null);
  const [scan, setScan] = useState("");
  const [packScan, setPackScan] = useState("");
  const [feedback, setFeedback] = useState("等待扫码");
  const [pickedIds, setPickedIds] = useState<Set<string>>(new Set());
  const [verifiedIds, setVerifiedIds] = useState<Set<string>>(new Set());
  const [selectedCarrier, setSelectedCarrier] = useState("");
  const [batchId, setBatchId] = useState<string | null>(null);
  const [tracking, setTracking] = useState<Record<string, string>>({});
  const [offline, setOffline] = useState(() => typeof navigator !== "undefined" && !navigator.onLine);

  const ordersQuery = useQuery({
    queryKey: ["erp", "f-orders"],
    queryFn: () => erpApi(api).fulfillmentOrders(),
    refetchInterval: 15_000,
    refetchIntervalInBackground: false,
  });
  const carriersQuery = useQuery({
    queryKey: ["erp", "carriers"],
    queryFn: () => erpApi(api).carriers(),
  });
  const batchesQuery = useQuery({
    queryKey: ["erp", "batches"],
    queryFn: () => erpApi(api).batches(),
    refetchInterval: 15_000,
    refetchIntervalInBackground: false,
  });
  const detailQuery = useQuery({
    queryKey: ["erp", "batch", batchId],
    queryFn: () => erpApi(api).batchDetail(batchId!),
    enabled: !!batchId,
    refetchInterval: 15_000,
    refetchIntervalInBackground: false,
  });

  useEffect(() => {
    const onOnline = () => setOffline(false);
    const onOffline = () => setOffline(true);
    window.addEventListener("online", onOnline);
    window.addEventListener("offline", onOffline);
    return () => {
      window.removeEventListener("online", onOnline);
      window.removeEventListener("offline", onOffline);
    };
  }, []);

  useEffect(() => {
    if (!batchId) scanRef.current?.focus();
    else packScanRef.current?.focus();
  }, [batchId, detailQuery.data]);

  const orders = (ordersQuery.data?.orders ?? []) as FOrder[];
  const carriers = ((carriersQuery.data?.carriers ?? []) as CarrierRow[]).filter((carrier) => carrier.is_active);
  const detail = detailQuery.data as BatchDetail | undefined;
  const detailOrders = detail?.orders ?? [];
  // A YunExpress label-acquisition failure is not the shipment saga's
  // ``partial`` state.  Keep the batch visible to the warehouse, but do not
  // let a PDA scan turn the successfully booked subset into a handover while
  // another provider order is unresolved.  Recovery/cancellation is exposed
  // by the full fulfillment workbench and enforced by the server as well.
  const bookingRequiresRecovery = ["booking_partial", "booking_failed"].includes(
    detail?.batch.status ?? "",
  ) || ["partial", "failed"].includes(detail?.batch.booking_status ?? "");
  const resumableBatches = ((batchesQuery.data?.batches ?? []) as BatchRow[])
    .filter((batch) => !["shipped", "cancelled", "completed"].includes(batch.status));
  const carrierId = selectedCarrier || carriers[0]?.id || "";
  const selectedOrders = useMemo(() => orders.filter((order) => pickedIds.has(order.id)), [orders, pickedIds]);
  const missingTracking = detailOrders.some((order) => !tracking[order.order_id]?.trim());
  const missingVerification = detailOrders.some((order) => !verifiedIds.has(order.order_id));

  const createBatch = useMutation({
    mutationFn: () => erpApi(api).createBatch({
      items: selectedOrders.map((order) => ({ order_id: order.id, carrier: carrierId })),
    }),
    onSuccess: (result) => {
      qc.invalidateQueries({ queryKey: ["erp"] });
      setBatchId(result.id);
      setPickedIds(new Set());
      setVerifiedIds(new Set());
      setTracking({});
      setFeedback(`批次已创建：${result.order_count} 单，请逐单扫码确认装箱`);
      toast.ok(`批次已创建（${result.order_count} 单）`);
    },
    onError: (error) => toast.err(error instanceof ApiClientError ? error.message : "创建批次失败"),
  });

  const ship = useMutation({
    mutationFn: () => erpApi(api).shipBatch(batchId!, tracking),
    onSuccess: (result) => {
      qc.invalidateQueries({ queryKey: ["erp"] });
      setFeedback(result.status === "processing" ? "发货请求已入队，处理中" : `已发货 ${result.shipped} 单`);
      toast.ok(result.status === "processing" ? "发货请求已入队" : `已发货 ${result.shipped} 单`);
      if (result.status === "processing") {
        void detailQuery.refetch();
      } else {
        setBatchId(null);
        setTracking({});
        setVerifiedIds(new Set());
      }
    },
    onError: (error) => toast.err(error instanceof ApiClientError ? error.message : "发货失败，未改变订单状态"),
  });

  const findOrder = (value: string) => orders.find((order) => order.id === value || order.order_no === value);
  const handlePickScan = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (event.key !== "Enter") return;
    event.preventDefault();
    const value = scan.trim();
    if (!value) return;
    const order = findOrder(value);
    if (!order) setFeedback("未匹配，未改变订单状态");
    else if (pickedIds.has(order.id)) setFeedback(`防重复：${order.order_no} 已加入拣货`);
    else {
      setPickedIds((current) => new Set(current).add(order.id));
      setFeedback(`已加入拣货：${order.order_no}`);
    }
    setScan("");
    window.setTimeout(() => scanRef.current?.focus(), 0);
  };

  const handlePackScan = (event: React.KeyboardEvent<HTMLInputElement>) => {
    if (event.key !== "Enter") return;
    event.preventDefault();
    if (bookingRequiresRecovery) {
      setFeedback("云途建单尚未恢复，不能确认交运；请在打单发货页重试或取消批次");
      return;
    }
    const value = packScan.trim();
    if (!value) return;
    const order = detailOrders.find((candidate) => candidate.order_id === value || candidate.order_no === value);
    if (!order) setFeedback("未匹配批次订单，未改变发货状态");
    else if (verifiedIds.has(order.order_id)) setFeedback(`防重复：${order.order_no} 已确认装箱`);
    else {
      setVerifiedIds((current) => new Set(current).add(order.order_id));
      setFeedback(`已确认装箱：${order.order_no}`);
    }
    setPackScan("");
    window.setTimeout(() => packScanRef.current?.focus(), 0);
  };

  const togglePick = (id: string) => setPickedIds((current) => {
    const next = new Set(current);
    next.has(id) ? next.delete(id) : next.add(id);
    return next;
  });

  return (
    <div className="space-y-4">
      <PageHeader title="PDA 拣货与发货" desc="触控与扫码工作流 · 只使用现有 ERP 履约 authority" />

      {offline && (
        <div role="alert" className="rounded-xl border border-yellow-500/40 bg-yellow-50 px-4 py-3 text-sm text-yellow-800">
          当前离线：只读数据可能已过期；创建批次和发货已禁用，恢复网络后再提交。
        </div>
      )}
      <div aria-live="polite" className="rounded-xl border border-accent/30 bg-accent/5 px-4 py-3 text-sm font-medium">
        {feedback}
      </div>

      {!batchId && (
        <>
        <Card title="继续未完成批次" desc="刷新或恢复网络后，从服务端重新打开未完成批次；不会恢复本地伪造状态">
          {batchesQuery.isPending ? <Loading label="加载未完成批次…" /> : batchesQuery.isError ? <ErrorBox msg={genericError} onRetry={() => batchesQuery.refetch()} /> : resumableBatches.length === 0 ? <Empty label="暂无可继续批次" /> : (
            <div className="grid gap-2 lg:grid-cols-2">
              {resumableBatches.map((batch) => (
                <button type="button" key={batch.id} onClick={() => { setBatchId(batch.id); setTracking({}); setVerifiedIds(new Set()); setFeedback(`已打开批次：${batch.name}`); }} className="min-h-[48px] rounded-xl border border-border bg-surface p-3 text-left hover:border-accent/60">
                  <div className="flex items-center justify-between gap-2"><b className="text-sm">{batch.name}</b><Badge tone={statusTone(batch.status)}>{batch.status}</Badge></div>
                  <p className="mt-1 text-xs text-dim">{batch.carrier_name || "—"} · {batch.order_count} 单 · {fmtTime(batch.created_at)}</p>
                </button>
              ))}
            </div>
          )}
        </Card>
        <Card title="1 · 扫码拣货" desc="扫码订单号或订单 ID；没有扫码专用后端端点，不展示 SKU 扫码动作">
          <div className="space-y-3">
            <input
              ref={scanRef}
              value={scan}
              onChange={(event) => setScan(event.target.value)}
              onKeyDown={handlePickScan}
              autoFocus
              inputMode="text"
              aria-label="扫码订单号或订单 ID"
              className="min-h-[48px] w-full rounded-xl border border-accent bg-panel px-4 text-base outline-none focus:shadow-focus"
              placeholder="扫码订单号 / 订单 ID，按 Enter 确认"
            />
            {ordersQuery.isPending ? <Loading label="加载待发货订单…" /> : ordersQuery.isError ? <ErrorBox msg={genericError} onRetry={() => ordersQuery.refetch()} /> : orders.length === 0 ? <Empty label="暂无待发货订单" /> : (
              <div className="grid gap-2 lg:grid-cols-2">
                {orders.map((order) => (
                  <button
                    type="button"
                    key={order.id}
                    onClick={() => togglePick(order.id)}
                    className={`min-h-[48px] rounded-xl border p-3 text-left transition ${pickedIds.has(order.id) ? "border-accent bg-accent/10" : "border-border bg-surface hover:border-accent/60"}`}
                    aria-pressed={pickedIds.has(order.id)}
                  >
                    <div className="flex items-center justify-between gap-2">
                      <b className="text-sm">{order.order_no}</b>
                      <span className="text-sm font-medium">{fmtMoney(order.total_cents, order.currency)}</span>
                    </div>
                    <p className="mt-1 text-xs text-dim">{order.items.map((item) => `${item.product_name}×${item.qty}`).join("、")}</p>
                    <p className="mt-1 text-xs text-dim">{addressText(order.address)} · {fmtTime(order.created_at)}</p>
                  </button>
                ))}
              </div>
            )}
            <div className="flex flex-col gap-2 sm:flex-row sm:items-center sm:justify-between">
              {carriersQuery.isError ? <span className="text-sm text-err">承运商数据加载失败，无法创建批次</span> : carriers.length === 0 ? <span className="text-sm text-dim">暂无可用承运商，无法创建批次</span> : (
                <label className="flex min-h-[48px] items-center gap-2 text-sm">
                  <span>承运商</span>
                  <select className="min-h-[48px] rounded-lg border border-border bg-panel px-3" value={carrierId} onChange={(event) => setSelectedCarrier(event.target.value)}>
                    {carriers.map((carrier) => <option key={carrier.id} value={carrier.id}>{carrier.name}</option>)}
                  </select>
                </label>
              )}
              <Button
                className="min-h-[48px]"
                disabled={offline || selectedOrders.length === 0 || !carrierId || createBatch.isPending || carriersQuery.isError}
                onClick={() => createBatch.mutate()}
              >
                {createBatch.isPending ? "创建中…" : `创建打单批次（${selectedOrders.length} 单）`}
              </Button>
            </div>
          </div>
        </Card>
        </>
      )}

      {batchId && (
        <Card title="2 · 扫码核验与发货" desc="确认装箱前必须逐单扫码；运单号由服务端发货接口校验">
          {detailQuery.isPending ? <Loading label="加载批次详情…" /> : detailQuery.isError ? <ErrorBox msg={genericError} onRetry={() => detailQuery.refetch()} /> : detailOrders.length === 0 ? <Empty label="批次暂无订单详情" /> : (
            <div className="space-y-3">
              {bookingRequiresRecovery && (
                <div role="alert" className="rounded-xl border border-yellow-500/40 bg-yellow-50 px-4 py-3 text-sm text-yellow-800">
                  云途部分面单已保留，但仍有订单未完成建单。请回到“打单发货”页重试云途下单或取消批次；恢复完成前不能确认交运。
                </div>
              )}
              <input
                ref={packScanRef}
                value={packScan}
                onChange={(event) => setPackScan(event.target.value)}
                onKeyDown={handlePackScan}
                disabled={bookingRequiresRecovery}
                inputMode="text"
                aria-label="扫码确认装箱订单"
                className="min-h-[48px] w-full rounded-xl border border-accent bg-panel px-4 text-base outline-none focus:shadow-focus"
                placeholder="扫码批次订单号 / 订单 ID，按 Enter 确认装箱"
              />
              {detailOrders.map((order) => {
                const verified = verifiedIds.has(order.order_id);
                const value = tracking[order.order_id] ?? "";
                return (
                  <div key={order.order_id} className="rounded-xl border border-border bg-surface p-3">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <b className="text-sm">{order.order_no}</b>
                      <Badge tone={verified ? "accent" : "warn"}>{verified ? "已扫码核验" : "待扫码确认装箱"}</Badge>
                    </div>
                    <p className="mt-1 text-xs text-dim">{order.items.map((item) => `${item.product_name}×${item.qty}`).join("、")}</p>
                    <p className="mt-1 text-xs text-dim">{addressText(order.address)} · {order.carrier_name || "—"}</p>
                    <p className="mt-1 text-xs text-dim">服务端 tracking_no：{order.tracking_no || "待提交"}</p>
                    <input
                      value={value}
                      onChange={(event) => setTracking((current) => ({ ...current, [order.order_id]: event.target.value }))}
                      disabled={bookingRequiresRecovery}
                      className="mt-3 min-h-[48px] w-full rounded-lg border border-border bg-panel px-3 text-base outline-none focus:border-accent"
                      placeholder={`运单号（${order.order_no}）`}
                      aria-label={`运单号 ${order.order_no}`}
                    />
                  </div>
                );
              })}
              <div className="flex flex-col gap-2 sm:flex-row sm:justify-end">
                <Button variant="ghost" className="min-h-[48px]" onClick={() => { setBatchId(null); setTracking({}); setVerifiedIds(new Set()); }}>返回批次列表</Button>
                <Button
                  className="min-h-[48px]"
                  disabled={offline || bookingRequiresRecovery || missingTracking || missingVerification || ship.isPending}
                  onClick={() => ship.mutate()}
                >
                  {ship.isPending ? "提交中…" : bookingRequiresRecovery ? "请先恢复云途建单" : missingVerification ? "请先扫码确认装箱" : missingTracking ? "请填写全部运单号" : "确认发货"}
                </Button>
              </div>
            </div>
          )}
        </Card>
      )}
      <p className="text-xs text-dim">写入动作由服务端权限、租户隔离和履约状态决定；本页的扫码核验仅是本设备防错检查，刷新后不会伪造为服务端状态。</p>
    </div>
  );
}
