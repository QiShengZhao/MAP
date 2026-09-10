import { useMemo, useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi, type ErpOutboxEvent } from "../api";
import { Badge, Card, Empty, ErrorBox, Loading, Modal, PageHeader, Table, statusTone } from "../components/ui";

type ExceptionKind = "health" | "event";
type ExceptionSeverity = "critical" | "warn";

interface ExceptionItem {
  id: string;
  kind: ExceptionKind;
  severity: ExceptionSeverity;
  title: string;
  description: string;
  status: string;
  source: string;
  createdAt: string;
  evidence: Record<string, unknown>;
}

const HEALTH_LABELS: Record<string, string> = {
  outbox_failed: "业务事件投递失败",
  outbox_dead: "业务事件投递终止",
  fulfillment_sagas_failed: "履约流程失败",
  fulfillment_sagas_dead: "履约流程终止或拒绝",
  pending_approvals: "待处理审批",
  overdue_purchase_orders: "逾期采购单",
  follow_ups_awaiting_connector: "渠道跟进待处理",
  follow_ups_failed: "供应商跟进失败",
  shipments_unpolled: "物流状态待更新",
};

const HIDDEN_ERROR = "错误详情已隐藏，请到受控日志查看";

function safeValue(value: unknown, key = ""): unknown {
  if (key === "error" || key === "last_error") return HIDDEN_ERROR;
  const sensitive = /secret|token|password|api[_-]?key|private[_-]?key|authorization/i.test(key) && key !== "secret_ref";
  if (sensitive) return "[已隐藏：仅允许 secret_ref]";
  if (Array.isArray(value)) return value.map((entry) => safeValue(entry));
  if (value && typeof value === "object") {
    return Object.fromEntries(Object.entries(value).map(([childKey, childValue]) => [childKey, safeValue(childValue, childKey)]));
  }
  return value;
}

function json(value: unknown): string {
  return JSON.stringify(safeValue(value), null, 2);
}

function healthExceptions(checks: Record<string, number>, generatedAt: string): ExceptionItem[] {
  return Object.entries(checks).filter(([, count]) => count > 0).map(([key, count]) => ({
    id: `health:${key}`,
    kind: "health",
    severity: key.includes("dead") || key.includes("failed") ? "critical" : "warn",
    title: HEALTH_LABELS[key] ?? key,
    description: `运行健康快照报告 ${count} 条待处理记录`,
    status: key.includes("dead") || key.includes("failed") ? "failed" : "pending",
    source: "/v1/erp/ops/health",
    createdAt: generatedAt,
    evidence: { check: key, count, generated_at: generatedAt },
  }));
}

function eventExceptions(events: ErpOutboxEvent[]): ExceptionItem[] {
  return events.filter((event) => ["failed", "dead"].includes(event.status)).map((event) => ({
    id: `event:${event.id}`,
    kind: "event",
    severity: event.status === "dead" ? "critical" : "warn",
    title: event.type,
    description: `业务事件 ${event.status}，已尝试 ${event.attempts}/${event.max_attempts} 次`,
    status: event.status,
    source: "/v1/erp/events",
    createdAt: event.created_at,
    evidence: { ...event, last_error: HIDDEN_ERROR },
  }));
}

function severityTone(severity: ExceptionSeverity): "err" | "warn" {
  return severity === "critical" ? "err" : "warn";
}

function ExceptionEvidence({ item, onClose }: { item: ExceptionItem; onClose: () => void }) {
  return <Modal open onClose={onClose} title="异常证据" width="max-w-2xl">
    <div className="space-y-4">
      <div>
        <div className="flex flex-wrap items-center gap-2"><Badge tone={severityTone(item.severity)}>{item.severity === "critical" ? "严重" : "需关注"}</Badge><Badge tone={statusTone(item.status)}>{item.status}</Badge></div>
        <h2 className="mt-2 text-lg font-semibold">{item.title}</h2>
        <p className="mt-1 text-sm text-dim">{item.description}</p>
      </div>
      <div className="grid gap-2 rounded-lg bg-surface p-3 text-xs text-dim"><div>来源：{item.source}</div><div>发生时间：{item.createdAt || "未提供"}</div><div>租户边界：由服务端认证上下文过滤</div></div>
      <section><h3 className="mb-2 text-sm font-semibold">事实快照</h3><pre className="max-h-64 overflow-auto whitespace-pre-wrap rounded-lg bg-surface p-3 text-xs">{json(item.evidence)}</pre></section>
      <div className="rounded-lg border border-border p-3 text-xs text-dim">此处用于查看异常依据。请在相应业务工作区处理订单、采购或物流问题。</div>
    </div>
  </Modal>;
}

export function ExceptionCenterPage() {
  const { api } = useAuth();
  const health = useQuery({ queryKey: ["erp", "exception-center", "health"], queryFn: () => erpApi(api).opsHealth() });
  const events = useQuery({ queryKey: ["erp", "exception-center", "events"], queryFn: () => erpApi(api).erpEvents({ page: 1, page_size: 200 }) });
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const items = useMemo(() => [
    ...healthExceptions(health.data?.checks ?? {}, health.data?.generated_at ?? ""),
    ...eventExceptions(events.data?.events ?? []),
  ].sort((a, b) => (a.severity === b.severity ? b.createdAt.localeCompare(a.createdAt) : a.severity === "critical" ? -1 : 1)), [events.data, health.data]);
  const selected = items.find((item) => item.id === selectedId);
  const loading = health.isPending || events.isPending;
  const errors = [health.error, events.error].filter(Boolean);

  return <div className="space-y-4">
    <PageHeader title="异常待办" desc="统一汇总电商运行健康与 业务事件投递失败事件；全部事实来自服务端电商接口" />
    {errors.length > 0 && <ErrorBox msg={`部分电商异常接口失败（${errors.length}/2），列表仅展示可验证数据`} />}
    <Card title="待处理异常" desc={loading ? "正在加载异常…" : `共 ${items.length} 项；健康汇总与具体事件可能涉及同一问题`}>
      {loading ? <Loading /> : items.length === 0 ? <Empty label="已返回的检查中没有异常记录" /> : <Table<ExceptionItem> rowKey={(item) => item.id} rows={items} onRowClick={(item) => setSelectedId(item.id)} cols={[
        { key: "severity", label: "级别", render: (item) => <Badge tone={severityTone(item.severity)}>{item.severity === "critical" ? "严重" : "需关注"}</Badge> },
        { key: "title", label: "异常", render: (item) => <div><p className="font-medium">{item.title}</p><p className="max-w-md truncate text-xs text-dim">{item.description}</p></div> },
        { key: "status", label: "状态", render: (item) => <Badge tone={statusTone(item.status)}>{item.status}</Badge> },
        { key: "kind", label: "类型", render: (item) => item.kind === "event" ? "业务事件" : "健康检查" },
        { key: "source", label: "证据来源", render: (item) => <span className="text-xs text-dim">{item.source}</span> },
        { key: "createdAt", label: "时间", render: (item) => <span className="text-xs text-dim">{item.createdAt || "未提供"}</span> },
      ]} />}
    </Card>
    {selected && <ExceptionEvidence item={selected} onClose={() => setSelectedId(null)} />}
  </div>;
}
