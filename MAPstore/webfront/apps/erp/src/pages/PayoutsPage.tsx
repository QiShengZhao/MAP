// 商家提现管理：平台打款 / 驳回 + 单商家结算总览（Shopify 式多商家）
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import {
  ApiClientError,
  Button,
  EmptyState,
  Spinner,
  commerceFinanceApi,
  type SellerPayoutRow,
} from "@shop/shared";
import { useCommerceAuth } from "../commerceAuth";
import { QueryError } from "../components/QueryError";

const money = (cents: number, currency = "USD") =>
  `${currency} ${(cents / 100).toFixed(2)}`;

const PAYOUT_STATUS: Record<string, { l: string; cls: string }> = {
  requested: { l: "审核中", cls: "bg-yellow-500/15 text-yellow-500" },
  paid: { l: "已打款", cls: "bg-ok/15 text-ok" },
  rejected: { l: "已驳回", cls: "bg-err/15 text-err" },
};
const PAGE_SIZE = 100;

export function PayoutsPage() {
  const { api, isPlatformAdmin } = useCommerceAuth();
  const admin = commerceFinanceApi(api);
  const qc = useQueryClient();
  const [status, setStatus] = useState("");
  const [page, setPage] = useState(1);
  const [err, setErr] = useState("");
  const [detail, setDetail] = useState<SellerPayoutRow | null>(null);
  // 打款指令已提交但 webhook 未回写（payout 仍 requested）的提现单
  const [settlePending, setSettlePending] = useState<string | null>(null);

  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: ["admin-payouts", status, page],
    queryFn: () => admin.listPayouts({ status: status || undefined, page, page_size: PAGE_SIZE }),
    enabled: isPlatformAdmin,
  });
  const payouts = data?.payouts ?? [];
  const settlement = useQuery({
    queryKey: ["commerce-shop-settlement", detail?.tenant_id],
    queryFn: () => admin.shopSettlement(detail!.tenant_id),
    enabled: isPlatformAdmin && !!detail,
    retry: false,
  });
  const summ = settlement.data;

  const invalidate = () => qc.invalidateQueries({ queryKey: ["admin-payouts"] });

  const refresh = () => { refetch(); };

  const settle = useMutation({
    mutationFn: (input: { id: string; approve: boolean; note?: string }) =>
      admin.settlePayout(input.id, { approve: input.approve, admin_note: input.note }),
    onSuccess: (data) => {
      setErr("");
      invalidate();
      void qc.invalidateQueries({ queryKey: ["commerce-shop-settlement"] });
      setSettlePending(data?.payout?.status === "requested" ? data.payout.id : null);
    },
    onError: (e: unknown) => setErr(e instanceof ApiClientError ? e.message : "操作失败"),
  });

  if (!isPlatformAdmin) return <p role="alert" className="p-6">仅 Commerce 管理员可管理提现。</p>;
  return (
    <div className="mx-auto max-w-5xl overflow-y-auto p-6">
      <h2 className="mb-1 text-lg font-semibold">提现管理</h2>
      <p className="mb-4 text-sm text-dim">商家提现审核 · 平台打款 / 驳回（Shopify 式多商家）</p>

      {err && <p role="alert" className="mb-3 text-sm text-err">{err}</p>}

      <div className="mb-4 flex flex-wrap items-center gap-2">
        <select
          className="rounded-md border border-border bg-panel px-2 py-1.5 text-sm outline-none focus:border-accent"
          value={status}
          onChange={(e) => { setStatus(e.target.value); setPage(1); }}
        >
          <option value="">全部状态</option>
          <option value="requested">审核中</option>
          <option value="paid">已打款</option>
          <option value="rejected">已驳回</option>
        </select>
        <Button variant="ghost" onClick={refresh}>刷新</Button>
      </div>

      <div aria-label="提现分页" className="mb-4 flex items-center gap-3 text-sm text-dim">
        <span>共 {data?.total ?? "—"} 笔 · 第 {page} 页</span>
        <Button variant="ghost" disabled={isLoading || page === 1} onClick={() => setPage(value => value - 1)}>上一页</Button>
        <Button variant="ghost" disabled={isLoading || isError || !data || !Number.isFinite(data.total) || page * PAGE_SIZE >= data.total} onClick={() => setPage(value => value + 1)}>下一页</Button>
      </div>

      {isLoading ? (
        <div className="flex justify-center py-10"><Spinner /></div>
      ) : isError ? (
        <QueryError error={error} onRetry={() => refetch()} label="提现数据加载失败" />
      ) : payouts.length === 0 ? (
        <EmptyState title="暂无提现申请" hint="商家提交提现后会出现在这里" />
      ) : (
        <div className="overflow-hidden rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead>
              <tr>
                <th className="px-4 py-3 text-left">商家</th>
                <th className="px-4 py-3 text-left">金额</th>
                <th className="px-4 py-3 text-left">方式 / 账户</th>
                <th className="px-4 py-3 text-left">状态</th>
                <th className="px-4 py-3 text-left">外部单号</th>
                <th className="px-4 py-3 text-left">申请时间</th>
                <th className="px-4 py-3 text-left">操作</th>
              </tr>
            </thead>
            <tbody>
              {payouts.map((p) => {
                const st = PAYOUT_STATUS[p.status] ?? PAYOUT_STATUS.requested;
                return (
                  <tr key={p.id} className="border-t border-border/60">
                    <td className="px-4 py-3">
                      <div className="font-medium">{p.store_name || "—"}</div>
                      <div className="text-xs text-dim">{p.seller_note || "—"}</div>
                    </td>
                    <td className="tnum px-4 py-3 font-semibold">{money(p.amount_cents, p.currency)}</td>
                    <td className="px-4 py-3">
                      <div>{p.method || "—"}</div>
                      <div className="font-mono text-xs text-dim">{p.account_info || "—"}</div>
                    </td>
                    <td className="px-4 py-3">
                      <span className={`rounded-full px-2 py-0.5 text-xs ${st.cls}`}>{st.l}</span>
                      {p.admin_note && <div className="mt-1 text-xs text-dim">{p.admin_note}</div>}
                      {p.id === settlePending && p.status === "requested" && (
                        <div className="mt-1 text-xs text-yellow-500">打款指令已提交，等待支付回调确认</div>
                      )}
                    </td>
                    <td className="px-4 py-3 font-mono text-xs text-dim">{p.external_ref || "—"}</td>
                    <td className="px-4 py-3 text-xs text-dim">
                      {new Date(p.created_at).toLocaleString()}
                    </td>
                    <td className="px-4 py-3">
                      <span className="row-actions">
                        <div className="flex flex-wrap gap-2">
                        <button className="text-accent hover:underline" onClick={() => setDetail(p)}>
                          结算详情
                        </button>
                        {p.status === "requested" && (
                          <>
                            <button
                              className="text-ok hover:underline"
                              disabled={settle.isPending || p.id === settlePending || !!p.external_ref}
                              onClick={() => { if (confirm(`确认向「${p.store_name}」打款 ${money(p.amount_cents, p.currency)}？`)) settle.mutate({ id: p.id, approve: true }); }}
                            >打款</button>
                            <button
                              className="text-err hover:underline"
                              disabled={settle.isPending || p.id === settlePending || !!p.external_ref}
                              onClick={() => {
                                const note = window.prompt("驳回原因（将退回冻结金额）", "");
                                if (note !== null) settle.mutate({ id: p.id, approve: false, note: note || undefined });
                              }}>驳回</button>
                          </>
                        )}
                      </div>
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {detail && (
        <div className="fixed inset-0 z-30 animate-fade-in bg-black/40" onClick={() => setDetail(null)}>
          <div role="dialog" aria-modal="true" aria-label="商家结算详情" className="absolute inset-y-0 right-0 flex max-h-full w-full animate-slide-in-right flex-col rounded-l-[20px] border border-border/60 bg-white/85 shadow-2xl backdrop-blur-2xl max-w-md" onClick={(e) => e.stopPropagation()}>
            <header className="flex shrink-0 items-center justify-between px-6 py-4">
              <h3 className="text-sm font-semibold">结算总览 · {detail.store_name || "商家"}</h3>
              <button onClick={() => setDetail(null)} className="flex h-7 w-7 items-center justify-center rounded-full text-dim transition-colors hover:bg-surface hover:text-text" title="关闭">✕</button>
            </header>
            <div className="flex-1 overflow-y-auto px-6 pb-6">
              <p className="mb-3 text-xs text-dim">提现单 {detail.id.slice(0, 8)}…</p>
              {settlement.isLoading ? (
                <div className="flex items-center gap-2 py-6 text-sm text-dim"><Spinner />结算明细加载中</div>
              ) : settlement.isError ? (
                <QueryError error={settlement.error} onRetry={() => settlement.refetch()} label="结算明细加载失败" />
              ) : summ ? (
                <div className="grid grid-cols-2 gap-3 text-sm">
                  {([
                    ["可提现余额", summ.balance_cents],
                    ["累计销售", summ.sales_cents],
                    ["平台抽成", summ.commission_cents],
                    ["退款冲回", summ.refund_cents],
                    ["提现审核中", summ.payout_pending_cents],
                    ["已打款", summ.payout_paid_cents],
                  ] as Array<[string, unknown]>).map(([label, v]) => (
                    <div key={label} className="rounded-md bg-surface p-2.5">
                      <p className="text-xs text-dim">{label}</p>
                      <p className="tnum mt-0.5 font-semibold">{typeof v === "number" && Number.isFinite(v) ? money(v, detail.currency) : "—"}</p>
                    </div>
                  ))}
                </div>
              ) : (
                <p className="text-sm text-dim">暂无结算数据</p>
              )}
              <div className="mt-4 flex justify-end">
                <Button variant="ghost" onClick={() => setDetail(null)}>关闭</Button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
