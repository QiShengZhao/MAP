import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, useAuth } from "@map/shared";
import { erpApi, type SupportTicketDetail, type SupportTicketRow } from "../api";
import { Badge, Card, Field, Modal, PageHeader, Pagination, Table, fmtTime, inputCls, selectCls, statusTone, useToast } from "../components/ui";
import { trackEvent } from "../lib/analytics";

const statusLabels: Record<string, string> = { open: "待回复", pending_customer: "等客户", resolved: "已解决", closed: "已关闭" };
const priorityLabels: Record<string, string> = { low: "低", normal: "普通", high: "高", urgent: "紧急" };

export function SupportPage() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [status, setStatus] = useState("open");
  const [sort, setSort] = useState<"recent" | "priority">("priority");
  const [page, setPage] = useState(1);
  const [detailId, setDetailId] = useState<string | null>(null);
  const pageSize = 20;
  const { data, isLoading, isError, refetch } = useQuery({
    queryKey: ["erp", "support", status, sort, page],
    queryFn: () => erpApi(api).supportTickets({ status: status || undefined, sort, limit: pageSize, offset: (page - 1) * pageSize }),
  });
  const { data: detail } = useQuery({
    queryKey: ["erp", "support-ticket", detailId], queryFn: () => erpApi(api).supportTicket(detailId!), enabled: !!detailId,
  });
  const invalidate = () => qc.invalidateQueries({ queryKey: ["erp", "support"] });
  const error = (e: unknown, fallback: string) => toast.err(e instanceof ApiClientError ? e.message : fallback);
  const claim = useMutation({ mutationFn: (id: string) => erpApi(api).claimSupportTicket(id), onSuccess: () => { invalidate(); toast.ok("工单已认领"); trackEvent(api, "ticket"); }, onError: (e) => error(e, "认领失败") });
  const setStatusMutation = useMutation({ mutationFn: (input: { id: string; status: string }) => erpApi(api).setSupportTicketStatus(input.id, input.status), onSuccess: () => { invalidate(); qc.invalidateQueries({ queryKey: ["erp", "support-ticket", detailId] }); toast.ok("状态已更新"); }, onError: (e) => error(e, "状态更新失败") });
  const rows = data?.tickets ?? [];
  return <div className="space-y-4">
    <PageHeader title="客服工单" desc="按 SLA 和优先级处理本店铺买家问题" />
    <Card bodyClass="p-4"><div className="flex flex-wrap items-center gap-2">
      {["open", "pending_customer", "resolved", "closed", ""].map((v) => <Button key={v} variant={status === v ? "primary" : "ghost"} onClick={() => { setStatus(v); setPage(1); }}>{v ? statusLabels[v] : "全部"}</Button>)}
      <select className={selectCls} value={sort} onChange={(e) => { setSort(e.target.value as typeof sort); setPage(1); }}><option value="priority">队列序</option><option value="recent">最后回复</option></select>
      <Button variant="ghost" onClick={() => refetch()}>刷新</Button>
    </div></Card>
    <Table<SupportTicketRow> rowKey={(r) => r.id} rows={rows} loading={isLoading} error={isError ? "工单加载失败" : null} onRetry={() => refetch()} empty="暂无工单" cols={[
      { key: "subject", label: "主题", render: (r) => <span className="font-medium">{r.subject}{r.is_guest && <span className="ml-2 text-xs text-dim">访客</span>}</span> },
      { key: "status", label: "状态", render: (r) => <Badge tone={statusTone(r.status)}>{statusLabels[r.status] ?? r.status}</Badge> },
      { key: "priority", label: "优先级", render: (r) => <Badge tone={r.priority === "urgent" ? "err" : r.priority === "high" ? "warn" : "neutral"}>{priorityLabels[r.priority] ?? r.priority}</Badge> },
      { key: "sla", label: "SLA", render: (r) => r.sla_breached ? <Badge tone="err">已超时</Badge> : r.first_reply_at ? "已首响" : r.sla_due_at ? fmtTime(r.sla_due_at) : "—" },
      { key: "order", label: "关联订单", render: (r) => r.order_no || "—" },
      { key: "last", label: "最后回复", render: (r) => fmtTime(r.last_reply_at) },
      { key: "op", label: "操作", render: (r) => <div className="flex gap-2"><Button onClick={() => setDetailId(r.id)}>处理</Button>{!r.assignee_id && <Button variant="ghost" onClick={() => claim.mutate(r.id)}>认领</Button>}</div> },
    ]} />
    <Pagination page={page} pageSize={pageSize} total={data?.total ?? 0} onPage={setPage} />
    <Modal open={!!detailId} onClose={() => setDetailId(null)} title={detail?.subject ?? "工单详情"} width="max-w-2xl">
      {detail && <SupportThread ticket={detail} onStatus={(next) => setStatusMutation.mutate({ id: detail.id, status: next })} onReply={async () => { invalidate(); qc.invalidateQueries({ queryKey: ["erp", "support-ticket", detailId] }); }} />}
    </Modal>
  </div>;
}

function SupportThread({ ticket, onStatus, onReply }: { ticket: SupportTicketDetail; onStatus: (status: string) => void; onReply: () => void }) {
  const { api } = useAuth();
  const toast = useToast();
  const [body, setBody] = useState("");
  const [template, setTemplate] = useState("");
  const { data: templates } = useQuery({ queryKey: ["erp", "support-templates"], queryFn: () => erpApi(api).supportTemplates() });
  const reply = useMutation({ mutationFn: () => erpApi(api).replySupportTicket(ticket.id, body.trim()), onSuccess: () => { setBody(""); toast.ok("已回复"); onReply(); trackEvent(api, "ticket"); }, onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "回复失败") });
  return <div className="space-y-4">
    <div className="flex flex-wrap gap-2 text-xs"><Badge tone={statusTone(ticket.status)}>{statusLabels[ticket.status] ?? ticket.status}</Badge>{ticket.order_no && <Badge>{ticket.order_no}</Badge>}{ticket.sla_breached && <Badge tone="err">SLA 已超时</Badge>}</div>
    <div className="max-h-[44vh] space-y-3 overflow-y-auto rounded-lg bg-surface p-4">{ticket.messages.map((message) => <div key={message.id} className="border-b border-border pb-3 last:border-0"><div className="flex justify-between text-xs text-dim"><span>{message.author_kind === "agent" ? message.author_name || "客服" : "客户"}</span><span>{fmtTime(message.created_at)}</span></div><p className="mt-1 whitespace-pre-wrap text-sm">{message.body}</p></div>)}</div>
    {ticket.status === "closed" ? <div className="flex justify-end"><Button onClick={() => onStatus("open")}>重开工单</Button></div> : <>
      <Field label="话术模板"><select className={selectCls} value={template} onChange={(e) => { const value = e.target.value; setTemplate(value); const selected = templates?.templates.find((t) => t.id === value); if (selected) setBody(selected.body); }}><option value="">插入话术模板…</option>{(templates?.templates ?? []).map((t) => <option key={t.id} value={t.id}>[{t.category}] {t.title}</option>)}</select></Field>
      <Field label="回复"><textarea className={`${inputCls} min-h-24`} value={body} onChange={(e) => setBody(e.target.value)} placeholder="回复客户…" /></Field>
      <div className="flex justify-end gap-2"><Button variant="ghost" onClick={() => onStatus("resolved")}>标记已解决</Button><Button variant="ghost" onClick={() => onStatus("closed")}>关闭工单</Button><Button disabled={!body.trim() || reply.isPending} onClick={() => reply.mutate()}>回复</Button></div>
    </>}
  </div>;
}
