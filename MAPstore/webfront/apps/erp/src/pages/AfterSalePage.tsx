import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useSearchParams } from "react-router-dom";
import { ApiClientError, Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi, type ShopRefundRequest, type ShopReturnRequest } from "../api";
import { Badge, Card, PageHeader, Pagination, Table, fmtMoney, fmtTime, statusTone, useToast } from "../components/ui";

const labels: Record<string, string> = { pending: "待审批", approved: "已通过", rejected: "已拒绝" };

export function AfterSalePage() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [params, setParams] = useSearchParams();
  const kind = params.get("kind") === "return" ? "return" : "refund";
  const allowedStatuses = kind === "return" ? ["requested", "approved", "rejected", ""] : ["pending", "approved", "rejected", ""];
  const defaultStatus = kind === "return" ? "requested" : "pending";
  const requestedStatus = params.has("status") ? params.get("status") ?? "" : defaultStatus;
  const status = allowedStatuses.includes(requestedStatus) ? requestedStatus : defaultStatus;
  const page = Math.max(1, Number(params.get("page") || "1") || 1);
  const pageSize = 50;
  const refundQuery = useQuery({
    queryKey: ["erp", "shop-refunds", status],
    queryFn: () => erpApi(api).shopRefundRequests(status || undefined),
    enabled: kind === "refund",
    refetchInterval: 15_000,
    refetchIntervalInBackground: false,
  });
  const returnQuery = useQuery({
    queryKey: ["erp", "shop-returns", status, page, pageSize],
    queryFn: () => erpApi(api).shopReturnRequests({ status: status || undefined, page, page_size: pageSize }),
    enabled: kind === "return",
    refetchInterval: 15_000,
    refetchIntervalInBackground: false,
  });
  const query = kind === "return" ? returnQuery : refundQuery;
  const data = refundQuery.data;
  const isLoading = query.isLoading;
  const isError = query.isError;
  const refetch = query.refetch;
  const error = (e: unknown, fallback: string) => toast.err(e instanceof ApiClientError ? e.message : fallback);
  const invalidate = () => {
    void qc.invalidateQueries({ queryKey: ["erp", "shop-refunds"] });
    void qc.invalidateQueries({ queryKey: ["erp", "shop-returns"] });
  };
  const approve = useMutation({
    mutationFn: (id: string) => erpApi(api).approveShopRefund(id),
    onSuccess: () => { invalidate(); toast.ok("退款已完成"); }, onError: (e) => error(e, "退款未完成"),
  });
  const reject = useMutation({
    mutationFn: (id: string) => erpApi(api).rejectShopRefund(id),
    onSuccess: () => { invalidate(); toast.ok("售后申请已拒绝"); }, onError: (e) => error(e, "拒绝失败"),
  });
  const approveReturn = useMutation({
    mutationFn: ({ id, return_address }: { id: string; return_address: Record<string, string> }) =>
      erpApi(api).approveShopReturn(id, { return_address }),
    onSuccess: () => { invalidate(); toast.ok("退货申请已通过"); },
    onError: (e) => error(e, "退货申请未通过"),
  });
  const rejectReturn = useMutation({
    mutationFn: (id: string) => erpApi(api).rejectShopReturn(id),
    onSuccess: () => { invalidate(); toast.ok("退货申请已拒绝"); },
    onError: (e) => error(e, "退货申请拒绝失败"),
  });
  const rows = data?.refund_requests ?? [];
  const chooseStatus = (value: string) => {
    const next = new URLSearchParams(params);
    next.set("status", value);
    next.delete("page");
    setParams(next, { replace: true });
  };
  const choosePage = (nextPage: number) => {
    const next = new URLSearchParams(params);
    next.set("page", String(nextPage));
    setParams(next, { replace: true });
  };
  const returnRows = returnQuery.data?.returns ?? [];
  const returnTotal = returnQuery.data?.total ?? 0;
  const approveReturnRequest = (row: ShopReturnRequest) => {
    if (!window.confirm(`确认通过 ${row.rma_no || row.order_no} 的退货申请？`)) return;
    let address = row.return_address ?? {};
    if (!Object.keys(address).length) {
      const line1 = window.prompt("请输入退货地址");
      if (!line1?.trim()) { toast.err("退货地址不能为空"); return; }
      address = { line1: line1.trim() };
    }
    approveReturn.mutate({ id: row.id, return_address: address });
  };
  return <div className="erp-t02-touch-targets space-y-4">
    <PageHeader title={kind === "return" ? "售后审批 · 退货待办" : "售后审批"} desc={kind === "return" ? "处理买家退货申请，状态与订单事实由 Order 服务确认" : "处理买家退款申请，库存回补由订单状态自动决定"} />
    <Card bodyClass="p-4"><div className="flex flex-wrap gap-2">
      {kind === "return" ? ["requested", "approved", "rejected", ""].map((v) => <Button key={v} variant={status === v ? "primary" : "ghost"} onClick={() => chooseStatus(v)}>{v === "requested" ? "待审批" : v === "approved" ? "已通过" : v === "rejected" ? "已拒绝" : "全部"}</Button>) : ["pending", "approved", "rejected", ""].map((v) => <Button key={v} variant={status === v ? "primary" : "ghost"} onClick={() => chooseStatus(v)}>{v ? labels[v] : "全部"}</Button>)}
      <Button variant="ghost" onClick={() => refetch()}>刷新</Button>
    </div></Card>
    {kind === "refund" && <Table<ShopRefundRequest> rowKey={(r) => r.id} rows={rows} loading={isLoading} error={isError ? "售后申请加载失败" : null} onRetry={() => refetch()} empty="暂无售后申请" cols={[
      { key: "order", label: "订单号", render: (r) => <span className="font-medium">{r.order_no}</span> },
      { key: "buyer", label: "买家", render: (r) => r.buyer_email || "访客" },
      { key: "amount", label: "退款金额", render: (r) => fmtMoney(r.amount_cents, r.currency) },
      { key: "reason", label: "理由", render: (r) => <span title={r.reason}>{r.reason || "未填写"}</span> },
      { key: "order_status", label: "订单", render: (r) => <Badge tone={statusTone(r.order_status)}>{r.order_status}</Badge> },
      { key: "status", label: "审批", render: (r) => <Badge tone={r.status === "approved" ? "accent" : r.status === "rejected" ? "err" : "warn"}>{labels[r.status] ?? r.status}</Badge> },
      { key: "created", label: "申请时间", render: (r) => fmtTime(r.created_at) },
      { key: "op", label: "操作", render: (r) => r.status === "pending" ? <div className="flex gap-2"><Button onClick={() => { if (window.confirm(`确认通过 ${r.order_no} 的退款申请？付款渠道确认成功后才会更新为已退款。`)) approve.mutate(r.id); }}>执行退款</Button><Button variant="danger" onClick={() => { if (window.confirm(`确认拒绝 ${r.order_no} 的退款申请？`)) reject.mutate(r.id); }}>拒绝</Button></div> : <span className="text-xs text-dim">{r.refund_id || (r.status === "approved" ? "需人工核对" : "已处理")}</span> },
    ]} />}
    {kind === "return" && <Table<ShopReturnRequest> rowKey={(r) => r.id} rows={returnRows} loading={isLoading} error={isError ? "退货申请加载失败" : null} onRetry={() => refetch()} empty="暂无退货申请" cols={[
      { key: "rma", label: "退货单号", render: (r) => <span className="font-medium">{r.rma_no || "—"}</span> },
      { key: "order", label: "订单号", render: (r) => r.order_no || "—" },
      { key: "buyer", label: "买家", render: (r) => r.buyer_email || "访客" },
      { key: "reason", label: "理由", render: (r) => <span title={r.reason}>{r.reason || "未填写"}</span> },
      { key: "status", label: "状态", render: (r) => <Badge tone={r.status === "approved" ? "accent" : r.status === "rejected" ? "err" : "warn"}>{r.status === "requested" ? "待审批" : r.status === "approved" ? "已通过" : r.status === "rejected" ? "已拒绝" : r.status}</Badge> },
      { key: "audit", label: "审计事实", render: (r) => r.audit?.actor_id ? `${r.audit.actor_id} · ${fmtTime(r.audit.decided_at)}` : "待审核" },
      { key: "created", label: "申请时间", render: (r) => fmtTime(r.created_at) },
      { key: "op", label: "操作", render: (r) => r.status === "requested" ? <div className="flex gap-2"><Button onClick={() => approveReturnRequest(r)}>通过</Button><Button variant="danger" onClick={() => { if (window.confirm(`确认拒绝 ${r.rma_no || r.order_no} 的退货申请？`)) rejectReturn.mutate(r.id); }}>拒绝</Button></div> : <span className="text-xs text-dim">已记录</span> },
    ]} />}
    {kind === "return" && <Pagination page={page} pageSize={pageSize} total={returnTotal} onPage={choosePage} />}
  </div>;
}
