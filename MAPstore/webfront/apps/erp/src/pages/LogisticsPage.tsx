import { useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { ApiClientError, Button, useAuth } from "@map/shared";
import { erpApi, type LogisticsShipment } from "../api";
import { Badge, Card, Empty, ErrorBox, Modal, PageHeader, Stat, fmtTime, inputCls, selectCls, statusTone } from "../components/ui";
import { CarriersPage } from "./CarriersPage";
import { FulfillmentPage } from "./FulfillmentPage";
import { FulfillmentRulesPage } from "./FulfillmentRulesPage";

const TABS = [
  { key: "monitor", label: "运单监控" },
  { key: "carriers", label: "物流承运商" },
  { key: "fulfillment", label: "打单发货" },
  { key: "rules", label: "订单规则" },
];

const statusLabel: Record<string, string> = {
  in_transit: "运输中", delivered: "已送达", exception: "异常", unregistered: "未注册",
  shipped: "已发货", pending: "待处理", cancelled: "已取消",
};

function shipmentTone(shipment: LogisticsShipment): "accent" | "err" | "warn" | "neutral" {
  if (shipment.status === "exception") return "err";
  if (shipment.tracking_supported && !shipment.track17_registered) return "warn";
  return statusTone(shipment.status === "in_transit" ? "shipped" : shipment.status);
}

function ShipmentStatus({ shipment }: { shipment: LogisticsShipment }) {
  return (
    <div className="flex flex-wrap items-center gap-1.5">
      <Badge tone={shipmentTone(shipment)}>{statusLabel[shipment.status] ?? shipment.status}</Badge>
      {shipment.status === "exception" && <Badge tone="err">需处理</Badge>}
      {shipment.tracking_supported && !shipment.track17_registered && <Badge tone="warn">未注册 17TRACK</Badge>}
    </div>
  );
}

function TrackingTimeline({ id }: { id: string }) {
  const { api } = useAuth();
  const tracking = useQuery({
    queryKey: ["erp", "logistics-tracking", id],
    queryFn: () => erpApi(api).shopShipmentTracking(id),
    retry: false,
  });
  if (tracking.isLoading) return <div className="py-12 text-center text-sm text-dim">加载轨迹中…</div>;
  if (tracking.isError) {
    const message = tracking.error instanceof ApiClientError ? tracking.error.message : "轨迹加载失败";
    return <ErrorBox msg={message} onRetry={() => tracking.refetch()} />;
  }
  const detail = tracking.data;
  if (!detail) return <Empty label="暂无轨迹数据" />;
  return (
    <div className="space-y-4 text-sm">
      <div className="flex flex-wrap items-center gap-2">
        <Badge tone={detail.status === "exception" ? "err" : detail.tracking_supported && !detail.track17_registered ? "warn" : "accent"}>
          {statusLabel[detail.status] ?? detail.status}
        </Badge>
        <span className="font-medium">{detail.carrier || "未填写承运商"}</span>
        <span className="text-dim">{detail.tracking_no || "无运单号"}</span>
      </div>
      {!detail.events.length ? <Empty label="暂无轨迹事件，系统会在轮询后补充。" /> : (
        <ol className="relative ml-2 border-l border-border pl-5">
          {detail.events.map((event, index) => (
            <li key={`${event.occurred_at ?? "event"}-${index}`} className="relative pb-5 last:pb-0">
              <span className="absolute -left-[25px] top-1 h-2.5 w-2.5 rounded-full border-2 border-panel bg-accent" />
              <p className="font-medium">{event.description || "状态更新"}</p>
              <p className="mt-1 text-xs text-dim">{fmtTime(event.occurred_at)} · {event.location || "—"}</p>
            </li>
          ))}
        </ol>
      )}
    </div>
  );
}

function ShipmentMonitor() {
  const { api } = useAuth();
  const [status, setStatus] = useState("");
  const [search, setSearch] = useState("");
  const [submittedSearch, setSubmittedSearch] = useState("");
  const [trackingId, setTrackingId] = useState<string | null>(null);
  const query = useQuery({
    queryKey: ["erp", "logistics-shipments", status, submittedSearch],
    queryFn: () => erpApi(api).logisticsShipments({
      status: status || undefined, q: submittedSearch || undefined,
    }),
    refetchInterval: 30_000,
    refetchIntervalInBackground: false,
  });
  const summary = query.data?.summary ?? { total: 0, in_transit: 0, delivered: 0, exception: 0, unregistered: 0 };
  const shipments = query.data?.shipments ?? [];

  return (
    <div className="space-y-4">
      <PageHeader title="运单监控" desc="统一查看商城订单的运输状态、轨迹注册与异常包裹" />
      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-5">
        <Stat label="全部运单" value={summary.total} />
        <Stat label="运输中" value={summary.in_transit} />
        <Stat label="已送达" value={summary.delivered} />
        <Stat label="异常" value={<span className={summary.exception ? "text-err" : ""}>{summary.exception}</span>} />
        <Stat label="未注册 17TRACK" value={<span className={summary.unregistered ? "text-yellow-600" : ""}>{summary.unregistered}</span>} />
      </div>
      <Card bodyClass="p-4">
        <div className="flex flex-wrap items-center gap-3">
          <select className={selectCls} aria-label="运单状态" value={status} onChange={(event) => setStatus(event.target.value)}>
            <option value="">全部状态</option>
            <option value="in_transit">运输中</option>
            <option value="delivered">已送达</option>
            <option value="exception">异常</option>
            <option value="unregistered">未注册</option>
          </select>
          <input className={`${inputCls} min-w-[220px] max-w-sm`} aria-label="订单号或运单号" placeholder="搜索订单号 / 运单号"
            value={search} onChange={(event) => setSearch(event.target.value)}
            onKeyDown={(event) => { if (event.key === "Enter") setSubmittedSearch(search.trim()); }} />
          <Button variant="ghost" onClick={() => setSubmittedSearch(search.trim())}>搜索</Button>
          <Button variant="ghost" onClick={() => query.refetch()}>刷新</Button>
          <span className="ml-auto text-xs text-dim">共 {shipments.length} 条</span>
        </div>
      </Card>
      <Card title="运单列表" desc="异常和未注册运单需要优先处理">
        {query.isLoading ? <div className="py-12 text-center text-sm text-dim">加载运单中…</div> : query.isError ? (
          <ErrorBox msg={query.error instanceof ApiClientError ? query.error.message : "运单加载失败"} onRetry={() => query.refetch()} />
        ) : shipments.length === 0 ? (
          <Empty label={status || submittedSearch ? "没有符合当前筛选的运单，请调整条件。" : "暂无商城运单；订单发货后会自动出现在这里。"} />
        ) : (
          <div className="overflow-x-auto">
            <table className="w-full min-w-[960px] text-sm">
              <thead><tr className="border-b border-border text-left text-xs text-dim">
                <th className="px-5 py-3">订单</th><th className="px-5 py-3">承运商 / 运单号</th>
                <th className="px-5 py-3">状态</th><th className="px-5 py-3">最新轨迹</th>
                <th className="px-5 py-3">事件</th><th className="px-5 py-3">时间</th><th className="px-5 py-3">操作</th>
              </tr></thead>
              <tbody>{shipments.map((shipment) => (
                <tr key={shipment.id} className={`border-b border-border/60 ${shipment.status === "exception" ? "bg-err/5" : shipment.tracking_supported && !shipment.track17_registered ? "bg-yellow-500/5" : ""}`}>
                  <td className="px-5 py-3"><p className="font-medium">{shipment.order_no || "—"}</p><p className="mt-1 text-xs text-dim">{shipment.order_id}</p></td>
                  <td className="px-5 py-3"><p>{shipment.carrier || "未填写承运商"}</p><p className="mt-1 font-mono text-xs text-dim">{shipment.tracking_no || "无运单号"}</p></td>
                  <td className="px-5 py-3"><ShipmentStatus shipment={shipment} /></td>
                  <td className="max-w-[280px] px-5 py-3"><p className="truncate">{shipment.latest_event?.description || "暂无轨迹事件"}</p><p className="mt-1 truncate text-xs text-dim">{shipment.latest_event ? `${fmtTime(shipment.latest_event.occurred_at)} · ${shipment.latest_event.location || "—"}` : "等待承运商更新"}</p></td>
                  <td className="px-5 py-3">{shipment.event_count ?? 0}</td>
                  <td className="px-5 py-3 text-xs text-dim">{fmtTime(shipment.delivered_at || shipment.shipped_at)}</td>
                  <td className="px-5 py-3"><Button variant="ghost" onClick={() => setTrackingId(shipment.id)}>查看轨迹</Button></td>
                </tr>
              ))}</tbody>
            </table>
          </div>
        )}
      </Card>
      <Modal open={!!trackingId} onClose={() => setTrackingId(null)} title="完整物流轨迹" width="max-w-xl">
        {trackingId && <TrackingTimeline id={trackingId} />}
      </Modal>
    </div>
  );
}

export function LogisticsPage() {
  const [params, setParams] = useSearchParams();
  const active = params.get("tab") ?? "monitor";

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-2">
        {TABS.map((t) => (
          <button
            key={t.key}
            onClick={() => setParams(t.key === "monitor" ? {} : { tab: t.key })}
            className={`rounded-full px-4 py-2 text-sm transition-colors ${
              active === t.key
                ? "bg-accent text-white"
                : "border border-border text-dim hover:bg-surface hover:text-text"
            }`}
          >
            {t.label}
          </button>
        ))}
      </div>

      {active === "monitor" && <ShipmentMonitor />}
      {active === "carriers" && <CarriersPage />}
      {active === "fulfillment" && <FulfillmentPage />}
      {active === "rules" && <FulfillmentRulesPage />}
    </div>
  );
}
