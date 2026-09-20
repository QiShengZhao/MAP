import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { Button } from "@shop/shared";
import { useCommerceAuth } from "../commerceAuth";
import { inputCls } from "./ui";

type Status = "ready" | "pending" | "unknown" | "error";
interface Readiness {
  tenant_id: string;
  checked_at: string;
  items: { key: string; title: string; status: Status; reason: string; source: string; href: string; evidence: unknown }[];
}
const labels: Record<Status, string> = { ready: "事实已核对", pending: "待处理", unknown: "尚不能判定", error: "读取失败" };

type AfterSalesSection = { pending?: unknown };
type AfterSalesEvidence = { refund_requests?: AfterSalesSection; return_requests?: AfterSalesSection };

function afterSalesLinks(row: Readiness["items"][number]) {
  if (row.key !== "after_sales_tasks" || !row.evidence || typeof row.evidence !== "object") return [];
  const evidence = row.evidence as AfterSalesEvidence;
  const base = row.href || "/orders?tab=after-sale";
  const link = (label: string, kind: string, status: string, count: unknown) =>
    typeof count === "number" && count > 0
      ? { label: `${label}（${count}）`, href: `${base}${base.includes("?") ? "&" : "?"}kind=${kind}&status=${status}` }
      : null;
  return [
    link("处理退款待办", "refund", "pending", evidence.refund_requests?.pending),
    link("查看退货待办", "return", "requested", evidence.return_requests?.pending),
  ].filter((item): item is { label: string; href: string } => item !== null);
}

export function OpeningReadinessChecklist() {
  const { api, session } = useCommerceAuth();
  const [draft, setDraft] = useState({ country: "", product_id: "", variant_id: "" });
  const [scope, setScope] = useState(draft);
  const query = useQuery({
    queryKey: ["erp", "opening-readiness", session?.tenantId, scope],
    queryFn: () => api.get<Readiness>("/v1/erp/opening-readiness", scope),
    retry: false,
  });
  return <section className="space-y-4 rounded-xl border border-border bg-panel p-4" aria-labelledby="opening-readiness-heading">
    <div className="flex flex-wrap items-center justify-between gap-3">
      <div><h2 id="opening-readiness-heading" className="font-semibold">开店准备清单</h2><p className="text-sm text-dim">只读当前租户事实，不计算完成率，也不代替完整交易验收。</p></div>
      <Button type="button" disabled={query.isFetching} onClick={() => { if (!query.isFetching) void query.refetch(); }}>刷新事实</Button>
    </div>
    <form className="flex flex-wrap items-end gap-3" onSubmit={e => { e.preventDefault(); if (query.isFetching) return; setScope({ country: draft.country.trim().toUpperCase(), product_id: draft.product_id.trim(), variant_id: draft.variant_id.trim() }); }}>
      <label className="min-w-0 text-sm">目的地国家（两位代码）<input className={inputCls} value={draft.country} maxLength={2} pattern="[A-Za-z]{2}" onChange={e => setDraft({ ...draft, country: e.target.value })} /></label>
      <label className="min-w-0 text-sm">商品 ID<input className={inputCls} value={draft.product_id} maxLength={36} onChange={e => setDraft({ ...draft, product_id: e.target.value })} /></label>
      <label className="min-w-0 text-sm">SKU ID（变体商品必填）<input className={inputCls} value={draft.variant_id} maxLength={36} onChange={e => setDraft({ ...draft, variant_id: e.target.value })} /></label>
      <Button type="submit" disabled={query.isFetching}>核对指定范围</Button>
    </form>
    {query.isFetching && <p role="status">正在读取真实配置…</p>}
    {query.isError && <div role="alert" className="flex flex-wrap items-center gap-3 text-err">
      <p>准备清单读取失败，当前状态不能判定。权限或服务错误不会算作未配置。</p>
      <Button type="button" aria-label="重新读取开店准备状态" disabled={query.isFetching} onClick={() => { if (!query.isFetching) void query.refetch(); }}>重新读取</Button>
    </div>}
    {query.data && <>
      <p className="text-xs text-dim">{query.isError ? "上次成功核对时间（最新读取失败）：" : "核对时间："}{new Date(query.data.checked_at).toLocaleString()}</p>
      <ul className="grid gap-3 md:grid-cols-2">{query.data.items.map(row => <li key={row.key} className="min-w-0 space-y-2 rounded-lg border border-border p-3">
        <div className="flex flex-wrap justify-between gap-2"><h3 className="font-medium">{row.title}</h3><span className={row.status === "error" ? "text-err" : row.status === "ready" ? "text-accent" : "text-warn"}>{labels[row.status]}</span></div>
        <p className="text-sm text-dim">{row.reason}</p>
        {row.evidence != null && <details className="text-xs"><summary>来源事实</summary><pre className="whitespace-pre-wrap break-all">{JSON.stringify(row.evidence, null, 2)}</pre></details>}
        <p className="break-words text-xs text-dim">来源：{row.source}</p>
        <div className="flex flex-wrap gap-3">
          <Link className="text-sm text-accent hover:underline" to={row.href}>打开配置入口</Link>
          {afterSalesLinks(row).map(link => <Link key={link.href} className="text-sm text-accent hover:underline" to={link.href}>{link.label} →</Link>)}
        </div>
      </li>)}</ul>
    </>}
  </section>;
}
