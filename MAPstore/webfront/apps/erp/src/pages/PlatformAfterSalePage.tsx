import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button, EmptyState, Spinner } from "@shop/shared";
import { useCommerceAuth } from "../commerceAuth";
import { erpApi, refundDecisionReason, type PlatformAuditEvent, type PlatformRefundRequest, type PlatformReturnRequest } from "../api";
import { QueryError } from "../components/QueryError";
import { Card, fmtTime, PageHeader, useToast } from "../components/ui";

type QueueRow =
  | { kind: "refund"; row: PlatformRefundRequest }
  | { kind: "return"; row: PlatformReturnRequest };

const LABELS: Record<string, string> = {
  pending: "待退款审核", requested: "待退货审核", approved: "已通过", rejected: "已拒绝",
};

export function PlatformAfterSalePage() {
  const { api: baseApi } = useCommerceAuth();
  const api = useMemo(() => erpApi(baseApi), [baseApi]);
  const toast = useToast();
  const client = useQueryClient();
  const [kind, setKind] = useState<"all" | "refund" | "return">("all");
  const [status, setStatus] = useState("pending");
  const [refundError, setRefundError] = useState("");
  const nativeStatus = status === "pending" ? ["pending", "requested"] : [status, status];
  const query = useQuery({
    queryKey: ["platform-after-sales", kind, status],
    retry: false,
    queryFn: async () => {
      const [refund, returned] = await Promise.all([
        kind === "return" ? Promise.resolve({ refund_requests: [] as PlatformRefundRequest[] }) : api.platformRefundRequests(nativeStatus[0]),
        kind === "refund" ? Promise.resolve({ returns: [] as PlatformReturnRequest[] }) : api.platformReturnRequests(nativeStatus[1]),
      ]);
      const tenants = [...new Set([...refund.refund_requests, ...returned.returns].map(row => row.tenant_id))];
      const feeds = await Promise.all(tenants.map(tenant => api.platformAfterSalesAudit(tenant)));
      const audit = feeds.flatMap(feed => feed.events).sort((a, b) => new Date(b.created_at).getTime() - new Date(a.created_at).getTime());
      return { refund: refund.refund_requests, returned: returned.returns, audit };
    },
  });
  const invalidate = () => client.invalidateQueries({ queryKey: ["platform-after-sales"] });
  const recover = (message: unknown, fallback: string) => { toast.err(message instanceof Error ? message.message : fallback); void query.refetch(); };
  const rejectRefund = useMutation({ mutationFn: ({ id, reason }: { id: string; reason: string }) => api.rejectPlatformRefund(id, { reason }), onSuccess: () => { toast.ok("平台已拒绝退款申请"); invalidate(); }, onError: e => recover(e, "退款审核失败") });
  const approveRefund = useMutation({ mutationFn: ({ id, reason }: { id: string; reason: string }) => api.approvePlatformRefund(id, { reason }), onSuccess: () => { toast.ok("平台已执行退款"); invalidate(); }, onError: e => recover(e, "退款执行失败") });
  const rejectReturn = useMutation({ mutationFn: ({ id, reason }: { id: string; reason: string }) => api.rejectPlatformReturn(id, { note: reason }), onSuccess: () => { toast.ok("平台已拒绝退货申请"); invalidate(); }, onError: e => recover(e, "退货审核失败") });
  const approveReturn = useMutation({ mutationFn: ({ id, address, reason }: { id: string; address: Record<string, string>; reason: string }) => api.approvePlatformReturn(id, { return_address: address, note: reason }), onSuccess: () => { toast.ok("平台已通过退货申请"); invalidate(); }, onError: e => recover(e, "退货审核失败") });
  const rows = useMemo<QueueRow[]>(() => {
    if (!query.data) return [];
    return [
      ...query.data.refund.map((row: PlatformRefundRequest) => ({ kind: "refund" as const, row })),
      ...query.data.returned.map((row: PlatformReturnRequest) => ({ kind: "return" as const, row })),
    ].sort((a, b) => new Date(b.row.created_at).getTime() - new Date(a.row.created_at).getTime());
  }, [query.data]);
  const reviewRefund = (row: PlatformRefundRequest, action: "approve" | "reject") => {
    setRefundError("");
    const input = window.prompt(action === "approve" ? "请输入平台退款审核原因（必填，最多1000字符）" : "请输入拒绝退款原因（必填，最多1000字符）", "");
    if (input === null) return;
    let reason: string;
    try { reason = refundDecisionReason(input); }
    catch (error) { setRefundError(error instanceof Error ? error.message : "退款审核原因无效"); return; }
    const confirmation = action === "approve" ? `确认执行 ${row.order_no} 的真实退款？` : `确认拒绝 ${row.order_no} 的退款申请？`;
    if (!window.confirm(confirmation)) return;
    (action === "approve" ? approveRefund : rejectRefund).mutate({ id: row.id, reason });
  };
  const approveReturnRequest = (row: PlatformReturnRequest) => {
    let address = row.return_address ?? {};
    if (!Object.keys(address).length) {
      const line1 = window.prompt("请输入退货地址");
      if (!line1?.trim()) { toast.err("退货地址不能为空"); return; }
      address = { line1: line1.trim() };
    }
    const reason = window.prompt("请输入平台审核备注（可选）", "") ?? "";
    if (window.confirm(`确认通过 ${row.rma_no || row.order_no} 的退货申请？`)) approveReturn.mutate({ id: row.id, address, reason: reason.trim() });
  };
  const renderRow = (item: QueueRow) => {
    if (item.kind === "refund") {
      const row = item.row;
      return <tr key={`refund-${row.id}`} className="border-t border-border/60"><td className="px-4 py-3"><div className="font-medium">退款</div><div className="font-mono text-xs text-dim">{row.id}</div></td><td className="px-4 py-3 font-mono text-xs">{row.tenant_id}</td><td className="px-4 py-3">{row.order_no || row.order_id}</td><td className="px-4 py-3"><div>{row.amount_cents} cents</div><div className="max-w-[220px] truncate text-xs text-dim" title={row.reason}>{row.reason || "未填写理由"}</div></td><td className="px-4 py-3"><span className="rounded-full bg-surface px-2 py-0.5 text-xs">{LABELS[row.status] ?? row.status}</span></td><td className="px-4 py-3 text-xs text-dim">{row.reviewed_by ? `${row.reviewed_by} · ${fmtTime(row.reviewed_at)}` : "待审核"}</td><td className="px-4 py-3">{row.status === "pending" ? <div className="flex gap-2"><Button disabled={approveRefund.isPending || rejectRefund.isPending} onClick={() => reviewRefund(row, "approve")}>执行退款</Button><Button disabled={approveRefund.isPending || rejectRefund.isPending} variant="danger" onClick={() => reviewRefund(row, "reject")}>拒绝</Button></div> : <span className="text-xs text-dim">已记录</span>}</td></tr>;
    }
    const row = item.row;
    return <tr key={`return-${row.id}`} className="border-t border-border/60"><td className="px-4 py-3"><div className="font-medium">退货</div><div className="font-mono text-xs text-dim">{row.rma_no}</div></td><td className="px-4 py-3 font-mono text-xs">{row.tenant_id}</td><td className="px-4 py-3">{row.order_no || row.order_id}</td><td className="px-4 py-3"><span className="max-w-[220px] truncate text-xs text-dim" title={row.reason}>{row.reason || "未填写理由"}</span></td><td className="px-4 py-3"><span className="rounded-full bg-surface px-2 py-0.5 text-xs">{LABELS[row.status] ?? row.status}</span></td><td className="px-4 py-3 text-xs text-dim">{row.audit?.actor_id ? `${row.audit.actor_id} · ${fmtTime(row.audit.decided_at)}` : "待审核"}</td><td className="px-4 py-3">{row.status === "requested" ? <div className="flex gap-2"><Button disabled={approveReturn.isPending || rejectReturn.isPending} onClick={() => approveReturnRequest(row)}>通过</Button><Button disabled={approveReturn.isPending || rejectReturn.isPending} variant="danger" onClick={() => { const reason = window.prompt("请输入拒绝退货原因"); if (!reason?.trim()) { toast.err("拒绝原因不能为空"); return; } if (window.confirm(`确认拒绝 ${row.rma_no || row.order_no} 的退货申请？`)) rejectReturn.mutate({ id: row.id, reason: reason.trim() }); }}>拒绝</Button></div> : <span className="text-xs text-dim">已记录</span>}</td></tr>;
  };
  return <div className="mx-auto max-w-7xl space-y-4">
    <PageHeader title="平台售后审核" desc="平台管理员处理跨商家的真实退款与退货申请；不虚构收入、工单或纠纷数据。" />
    {refundError && <p role="alert" className="rounded-lg border border-err/25 bg-err/5 px-4 py-3 text-sm text-err">{refundError}</p>}
    <Card bodyClass="p-4"><div className="flex flex-wrap items-center gap-2">
      <select aria-label="售后类型" className="rounded-md border border-border bg-panel px-2 py-1.5 text-sm" value={kind} onChange={e => setKind(e.target.value as typeof kind)}><option value="all">退款与退货</option><option value="refund">退款申请</option><option value="return">退货申请</option></select>
      <select aria-label="售后状态" className="rounded-md border border-border bg-panel px-2 py-1.5 text-sm" value={status} onChange={e => setStatus(e.target.value)}><option value="pending">待处理</option><option value="approved">已通过</option><option value="rejected">已拒绝</option><option value="">全部状态</option></select>
      <Button variant="ghost" onClick={() => query.refetch()}>刷新</Button>
    </div></Card>
    <div className="rounded-lg border border-amber-500/30 bg-amber-500/5 px-4 py-3 text-sm text-dim">队列来源为 Order 服务的 RefundRequest / ReturnRequest。当前系统没有持久化支付争议申请实体，因此本页不会把日志、退款回执或订单状态冒充争议工单。</div>
    {query.isLoading ? <div className="flex justify-center py-12"><Spinner /></div> : query.isError ? <QueryError error={query.error} onRetry={() => query.refetch()} label="平台售后队列加载失败" /> : rows.length === 0 ? <EmptyState title="暂无真实售后申请" hint="当前筛选范围内没有退款或退货申请" /> : <div className="overflow-x-auto rounded-lg border border-border"><table className="w-full min-w-[1050px] text-sm"><thead><tr><th className="px-4 py-3 text-left">类型 / 单号</th><th className="px-4 py-3 text-left">商家租户</th><th className="px-4 py-3 text-left">订单</th><th className="px-4 py-3 text-left">金额 / 理由</th><th className="px-4 py-3 text-left">状态</th><th className="px-4 py-3 text-left">审计事实</th><th className="px-4 py-3 text-left">操作</th></tr></thead><tbody>{rows.map(renderRow)}</tbody></table></div>}
    {query.data?.audit.length ? <Card bodyClass="p-4"><h2 className="font-medium">最近平台售后审计</h2><div className="mt-3 space-y-2">{query.data.audit.slice(0, 8).map((event: PlatformAuditEvent) => <div key={event.id} className="flex flex-wrap items-center gap-x-3 gap-y-1 border-t border-border/60 pt-2 text-xs"><span className="font-medium">{event.action}</span><span className="font-mono text-dim">{event.entity_id}</span><span>{event.actor_id || "平台管理员"}</span><span className="text-dim">{fmtTime(event.created_at)}</span>{event.after_json?.decision_reason ? <span className="text-dim">原因：{String(event.after_json.decision_reason)}</span> : event.after_json?.note ? <span className="text-dim">备注：{String(event.after_json.note)}</span> : null}</div>)}</div></Card> : null}
  </div>;
}
