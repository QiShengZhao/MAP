import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi, type PlatformReview } from "../api";
import { QueryError } from "../components/QueryError";
import { Card, PageHeader, Pagination, fmtTime, inputCls, selectCls, useToast } from "../components/ui";

const PAGE_SIZE = 20;
const statusLabel: Record<string, string> = { pending: "待审核", published: "已发布", rejected: "已拒绝" };

export function PlatformReviewGovernancePage() {
  const { api, isPlatformAdmin } = useAuth();
  const client = useMemo(() => erpApi(api), [api]);
  const queryClient = useQueryClient();
  const toast = useToast();
  const [status, setStatus] = useState("");
  const [page, setPage] = useState(1);
  const [selectedId, setSelectedId] = useState<string | null>(null);
  const [reason, setReason] = useState("");
  const list = useQuery({
    queryKey: ["platform-reviews", status, page],
    enabled: isPlatformAdmin,
    queryFn: () => client.platformReviews({ status: status || undefined, page, page_size: PAGE_SIZE }),
  });
  const detail = useQuery({
    queryKey: ["platform-review", selectedId],
    enabled: isPlatformAdmin && !!selectedId,
    queryFn: async () => {
      const [review, audit] = await Promise.all([client.platformReview(selectedId!), client.platformReviewAudit(selectedId!)]);
      return { review, events: audit.events };
    },
  });
  const moderate = useMutation({
    mutationFn: ({ id, next }: { id: string; next: "published" | "rejected" }) => client.moderatePlatformReview(id, { status: next, reason: reason.trim() }),
    onSuccess: () => {
      toast.ok("评价审核结果已保存");
      setReason("");
      void queryClient.invalidateQueries({ queryKey: ["platform-reviews"] });
      void queryClient.invalidateQueries({ queryKey: ["platform-review", selectedId] });
    },
    onError: (error) => toast.err(error instanceof ApiClientError ? error.message : "审核失败，请重试"),
  });
  if (!isPlatformAdmin) return <Card title="评价审核"><p>此功能仅限平台管理员。</p></Card>;
  const reviews = list.data?.reviews ?? [];
  const selected = detail.data?.review;
  const events = detail.data?.events ?? [];
  const selectReview = (review: PlatformReview) => { setSelectedId(review.id); setReason(""); };
  return <div className="space-y-5">
    <PageHeader title="平台商品评价审核" desc="仅处理商品评价（ProductReview），不是商家服务评价；购买验证由订单服务端事实决定。" />
    <div className="grid gap-5 xl:grid-cols-[minmax(0,1.35fr)_minmax(360px,.65fr)]">
      <Card title="商品评价队列" desc="仅展示真实 ProductReview 记录，不提供无效果统计按钮。">
        <div className="mb-4 flex items-center gap-3"><label className="text-sm text-muted" htmlFor="platform-review-status">状态</label><select id="platform-review-status" aria-label="评价状态" className={selectCls} value={status} onChange={e => { setStatus(e.target.value); setPage(1); }}><option value="">全部状态</option><option value="pending">待审核</option><option value="published">已发布</option><option value="rejected">已拒绝</option></select></div>
        {list.isError && <QueryError error={list.error} onRetry={() => list.refetch()} label="评价队列读取失败" />}
        {list.isLoading && <p className="py-8 text-center text-muted">正在读取真实评价…</p>}
        {!list.isLoading && !list.isError && <div className="overflow-x-auto"><table className="w-full text-left text-sm"><thead><tr className="border-b border-border text-muted"><th className="px-3 py-2">评价</th><th className="px-3 py-2">商家</th><th className="px-3 py-2">状态</th><th className="px-3 py-2">时间</th></tr></thead><tbody>{reviews.map(review => <tr key={review.id} className={`cursor-pointer border-b border-border/60 hover:bg-surface ${selectedId === review.id ? "bg-surface" : ""}`} onClick={() => selectReview(review)}><td className="max-w-[360px] px-3 py-3"><div className="font-medium">{review.title || "无标题"}</div><div className="truncate text-muted">{review.body || "无正文"}</div><div className="text-xs text-muted">评分 {review.rating} · {review.product_id}</div></td><td className="px-3 py-3 font-mono text-xs">{review.tenant_id}</td><td className="px-3 py-3">{statusLabel[review.status] ?? review.status}</td><td className="whitespace-nowrap px-3 py-3 text-muted">{fmtTime(review.created_at)}</td></tr>)}</tbody></table>{!reviews.length && <p className="py-8 text-center text-muted">暂无真实评价</p>}</div>}
        {list.data && <Pagination page={list.data.page} pageSize={list.data.page_size} total={list.data.total} onPage={setPage} />}
      </Card>
      <Card title="评价详情与审计" desc="选择队列中的一条评价查看详情；审核动作仅对待审核状态开放。">
        {!selectedId && <p className="py-8 text-muted">请选择一条商品评价。</p>}
        {detail.isError && <QueryError error={detail.error} onRetry={() => detail.refetch()} label="评价详情读取失败" />}
        {detail.isLoading && <p className="py-8 text-muted">正在读取详情…</p>}
        {selected && !detail.isError && <div className="space-y-4 text-sm"><dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-2"><dt className="text-muted">评价类型</dt><dd>商品评价（ProductReview，非商家服务评价）</dd><dt className="text-muted">评价 ID</dt><dd className="break-all font-mono text-xs">{selected.id}</dd><dt className="text-muted">商家</dt><dd className="font-mono text-xs">{selected.tenant_id}</dd><dt className="text-muted">商品</dt><dd className="font-mono text-xs">{selected.product_id}</dd><dt className="text-muted">买家昵称</dt><dd>{selected.display_name}</dd><dt className="text-muted">购买验证</dt><dd>{selected.verified_purchase ? "已验证购买" : selected.verification_state === "unavailable" ? "暂无法验证购买（不标记已购）" : "未验证购买（仍可审核内容）"}</dd><dt className="text-muted">状态</dt><dd>{statusLabel[selected.status] ?? selected.status}</dd><dt className="text-muted">审核人</dt><dd>{selected.reviewed_by || "—"}</dd><dt className="text-muted">审核时间</dt><dd>{selected.reviewed_at ? fmtTime(selected.reviewed_at) : "—"}</dd></dl><div className="rounded-lg border border-border bg-surface p-3"><div className="font-medium">{selected.title || "无标题"}</div><p className="mt-2 whitespace-pre-wrap text-muted">{selected.body || "无正文"}</p></div>{selected.status === "pending" && <div className="space-y-2"><label className="text-sm font-medium" htmlFor="platform-review-reason">审核原因</label><textarea id="platform-review-reason" className={`${inputCls} min-h-24`} maxLength={1000} value={reason} onChange={e => setReason(e.target.value)} placeholder="填写本次审核依据，结果会进入审计记录"/><div className="flex gap-2"><Button disabled={moderate.isPending || !reason.trim()} onClick={() => moderate.mutate({ id: selected.id, next: "published" })}>通过并发布</Button><Button disabled={moderate.isPending || !reason.trim()} variant="ghost" onClick={() => moderate.mutate({ id: selected.id, next: "rejected" })}>拒绝</Button></div></div>}<div><h3 className="mb-2 font-medium">平台审计</h3>{events.length ? <div className="space-y-2">{events.map(event => <div key={event.id} className="rounded border border-border p-2 text-xs"><div>{event.after_json?.status ? `结果：${String(event.after_json.status)}` : "已审核"} · {event.actor_id || "未知操作者"}</div><div className="text-muted">{fmtTime(event.created_at)} · {String(event.after_json?.decision_reason || event.after_json?.reason || "原因见审计元数据")}</div></div>)}</div> : <p className="text-muted">暂无审核审计记录</p>}</div></div>}
      </Card>
    </div>
  </div>;
}
