import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi, type ShopRefundRequest } from "../api";
import { Badge, Card, PageHeader, Table, fmtMoney, fmtTime, statusTone, useToast } from "../components/ui";

const labels: Record<string, string> = { pending: "待审批", approved: "已通过", rejected: "已拒绝" };

export function AfterSalePage() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [status, setStatus] = useState("pending");
  const { data, isLoading, isError, refetch } = useQuery({
    queryKey: ["erp", "shop-refunds", status],
    queryFn: () => erpApi(api).shopRefundRequests(status || undefined),
    refetchInterval: 15_000,
    refetchIntervalInBackground: false,
  });
  const error = (e: unknown, fallback: string) => toast.err(e instanceof ApiClientError ? e.message : fallback);
  const invalidate = () => qc.invalidateQueries({ queryKey: ["erp", "shop-refunds"] });
  const approve = useMutation({
    mutationFn: (id: string) => erpApi(api).approveShopRefund(id),
    onSuccess: () => { invalidate(); toast.ok("退款已完成"); }, onError: (e) => error(e, "退款未完成"),
  });
  const reject = useMutation({
    mutationFn: (id: string) => erpApi(api).rejectShopRefund(id),
    onSuccess: () => { invalidate(); toast.ok("售后申请已拒绝"); }, onError: (e) => error(e, "拒绝失败"),
  });
  const rows = data?.refund_requests ?? [];
  return <div className="space-y-4">
    <PageHeader title="售后审批" desc="处理买家退款申请，库存回补由订单状态自动决定" />
    <Card bodyClass="p-4"><div className="flex flex-wrap gap-2">
      {["pending", "approved", "rejected", ""].map((v) => <Button key={v} variant={status === v ? "primary" : "ghost"} onClick={() => setStatus(v)}>{v ? labels[v] : "全部"}</Button>)}
      <Button variant="ghost" onClick={() => refetch()}>刷新</Button>
    </div></Card>
    <Table<ShopRefundRequest> rowKey={(r) => r.id} rows={rows} loading={isLoading} error={isError ? "售后申请加载失败" : null} onRetry={() => refetch()} empty="暂无售后申请" cols={[
      { key: "order", label: "订单号", render: (r) => <span className="font-medium">{r.order_no}</span> },
      { key: "buyer", label: "买家", render: (r) => r.buyer_email || "访客" },
      { key: "amount", label: "退款金额", render: (r) => fmtMoney(r.amount_cents, r.currency) },
      { key: "reason", label: "理由", render: (r) => <span title={r.reason}>{r.reason || "未填写"}</span> },
      { key: "order_status", label: "订单", render: (r) => <Badge tone={statusTone(r.order_status)}>{r.order_status}</Badge> },
      { key: "status", label: "审批", render: (r) => <Badge tone={r.status === "approved" ? "accent" : r.status === "rejected" ? "err" : "warn"}>{labels[r.status] ?? r.status}</Badge> },
      { key: "created", label: "申请时间", render: (r) => fmtTime(r.created_at) },
      { key: "op", label: "操作", render: (r) => r.status === "pending" ? <div className="flex gap-2"><Button onClick={() => { if (window.confirm(`确认通过 ${r.order_no} 的退款申请？付款渠道确认成功后才会更新为已退款。`)) approve.mutate(r.id); }}>执行退款</Button><Button variant="danger" onClick={() => { if (window.confirm(`确认拒绝 ${r.order_no} 的退款申请？`)) reject.mutate(r.id); }}>拒绝</Button></div> : <span className="text-xs text-dim">{r.refund_id || (r.status === "approved" ? "需人工核对" : "已处理")}</span> },
    ]} />
  </div>;
}
