import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi } from "../api";
import { Card, PageHeader, Stat, fmtMoney } from "../components/ui";

const ERP_EVENT_LABELS: Record<string, string> = {
  page_view: "页面浏览",
  login: "登录",
  logout: "退出",
  ship: "发货",
  purchase: "采购",
  ticket: "客服工单",
};

function formatAmounts(rows: Array<{ currency: string; amount_cents: number }>) {
  return rows.length
    ? rows.map((row) => `${row.currency} ${(row.amount_cents / 100).toFixed(2)}`).join(" · ")
    : "—";
}

export function StatsPage() {
  const { api } = useAuth();
  const [question, setQuestion] = useState("");
  const [days, setDays] = useState(7);
  const [market, setMarket] = useState("");
  const { data } = useQuery({ queryKey: ["erp", "stats"], queryFn: () => erpApi(api).statsOverview() });
  const { data: analytics } = useQuery({ queryKey: ["erp", "analytics", days], queryFn: () => erpApi(api).analyticsOverview(days) });
  const merchantFunnel = useQuery({ queryKey: ["erp", "merchant-funnel", days, market], queryFn: () => erpApi(api).merchantFunnel(days, market), retry: false, refetchOnWindowFocus: true });
  const visibleFunnel = merchantFunnel.isSuccess && !merchantFunnel.isFetching ? merchantFunnel.data : undefined;
  const ask = useMutation({ mutationFn: (q: string) => erpApi(api).statsAsk(q) });

  const erpEvents = analytics?.erp.events ?? {};

  return (
    <div className="space-y-4">
      <PageHeader title="数据统计" desc="销售、利润与转化指标来自电商服务端；经营问数是可选内容增强，不影响核心报表" />
      <div className="grid grid-cols-3 gap-4">
        <Stat label="30 日销量" value={data?.sold_30d ?? 0} />
        <Stat label="30 日 GMV" value={fmtMoney(data?.gmv_cents ?? 0)} />
        <Stat label="30 日预估利润" value={fmtMoney(data?.profit_cents ?? 0)} />
      </div>

      <Card
        title="📈 运营分析"
        desc="电商工作台商家行为 + 商城买家行为（自埋点）"
        actions={
          <div className="flex items-center gap-2">
            {[7, 30].map((d) => (
              <Button key={d} variant={days === d ? "primary" : "ghost"} onClick={() => setDays(d)}>
                {d} 天
              </Button>
            ))}
          </div>
        }
      >
        <div className="grid gap-4 md:grid-cols-2">
          <div className="rounded-lg bg-surface p-4">
            <h3 className="mb-3 text-sm font-semibold">商家端使用</h3>
            <div className="grid grid-cols-2 gap-3">
              <Stat label="页面浏览" value={analytics?.erp.page_views ?? 0} />
              <Stat label="活跃账号" value={analytics?.erp.active_users ?? 0} />
            </div>
            <div className="mt-3 grid grid-cols-2 gap-2">
              {Object.entries(ERP_EVENT_LABELS)
                .filter(([k]) => k !== "page_view")
                .map(([k, label]) => (
                  <div key={k} className="rounded border border-border px-3 py-2 text-sm">
                    <span className="text-dim">{label}</span>
                    <span className="float-right font-semibold">{erpEvents[k] ?? 0}</span>
                  </div>
                ))}
            </div>
            <div className="mt-3 space-y-1">
              {(analytics?.erp.top_pages ?? []).slice(0, 5).map((p) => (
                <div key={p.path} className="flex justify-between text-xs text-dim">
                  <span className="truncate">{p.path || "/"}</span>
                  <span>{p.count}</span>
                </div>
              ))}
            </div>
          </div>

          <div role="region" aria-label="商家经营漏斗" className="rounded-lg bg-surface p-4">
            <div className="mb-1 flex items-center justify-between gap-3"><h3 className="text-sm font-semibold">商家经营漏斗</h3><Button type="button" disabled={merchantFunnel.isFetching} onClick={() => void merchantFunnel.refetch()}>{merchantFunnel.isError ? "重试" : "刷新"}</Button></div>
            <label className="mb-2 flex items-center gap-2 text-xs text-dim">市场国家代码
              <input aria-label="市场国家代码" value={market} maxLength={2} onChange={(e) => setMarket(e.target.value.replace(/[^a-z]/gi, "").toUpperCase())}
                className="w-20 rounded border border-border bg-surface px-2 py-1 text-sm text-main outline-none focus:border-accent" placeholder="全部" />
            </label>
            <p className="mb-3 text-xs text-dim">
              {visibleFunnel
                ? `UTC ${visibleFunnel.window.start} 至 ${visibleFunnel.window.end}（结束不含）${market ? `；市场 ${market}` : "；全部市场"}`
                : `最近 ${days} 天；${merchantFunnel.isError ? "读取失败" : "正在读取商家隔离的订单事实"}`}
            </p>
            {merchantFunnel.isError && <p role="alert" className="mb-3 text-sm text-err">经营漏斗加载失败；未显示任何缓存或推测数据。</p>}
            <div className="mt-3 space-y-2">
              {(visibleFunnel?.stages ?? []).map((stage) => (
                <div key={stage.key} className="flex justify-between gap-3 text-sm">
                  <span className="text-dim">{stage.label}</span>
                  <span className={stage.status === "available" ? "font-semibold" : "text-xs text-dim"} title={stage.reason}>
                    {stage.status === "available" ? stage.count : "当前不可归因"}
                  </span>
                </div>
              ))}
            </div>
            {visibleFunnel && (
              <div className="mt-4 space-y-2 border-t border-border pt-3 text-xs">
                <p><span className="text-dim">GMV（支付确认）</span><span className="float-right font-medium">{formatAmounts(visibleFunnel.money.gmv_by_currency)}</span></p>
                <p><span className="text-dim">退款（支付确认）</span><span className="float-right font-medium">{formatAmounts(visibleFunnel.money.refunds_by_currency)}</span></p>
                <p><span className="text-dim">净额（GMV - 退款）</span><span className="float-right font-medium">{formatAmounts(visibleFunnel.money.net_by_currency)}</span></p>
                <p className="text-dim">{visibleFunnel.money.dedupe_note}</p>
                <p className="text-dim">{visibleFunnel.money.currency_note}</p>
                <p className="text-dim">来源：{visibleFunnel.attribution.basis}；空值显示为 unknown。</p>
                {visibleFunnel.attribution.paid_orders_by_source.map((row) => (
                  <span key={row.source} className="mb-1 mr-1 inline-block rounded-full bg-accent/10 px-2 py-1 text-xs">
                    {row.source} · {row.count}
                  </span>
                ))}
                {visibleFunnel.attribution.paid_orders_by_content.map((row) => (
                  <span key={row.source_id} className="mb-1 mr-1 inline-block rounded-full bg-emerald-500/10 px-2 py-1 text-xs">
                    内容 {row.source_id} · {row.count}
                  </span>
                ))}
              </div>
            )}
          </div>
        </div>
      </Card>

      <Card title="经营问数（可选增强）" desc="通过 ERP 统计接口分析已聚合销售数据；扩展未配置或请求失败时会明确显示，核心报表仍可使用">
        <div className="flex gap-2">
          <input value={question} onChange={(e) => setQuestion(e.target.value)}
            onKeyDown={(e) => e.key === "Enter" && question.trim() && ask.mutate(question)}
            className="flex-1 rounded-md border border-border bg-surface px-3 py-2 text-sm outline-none focus:border-accent"
            placeholder="例如：近 30 日哪个商品利润最高？哪些 SKU 需要补货？" />
          <Button disabled={ask.isPending || !question.trim()} onClick={() => ask.mutate(question)}>
            {ask.isPending ? "分析中…" : "提问"}
          </Button>
        </div>
        {ask.data && (
          <div className="mt-4 space-y-2 rounded-lg bg-accent/10 p-4">
            <p className="text-sm">{ask.data.answer}</p>
            {ask.data.insights?.map((i, k) => (
              <p key={k} className="text-xs text-dim">• {i}</p>
            ))}
          </div>
        )}
        {ask.error && <p role="alert" className="mt-3 text-sm text-err">经营问数请求失败；未生成分析结果。</p>}
      </Card>

      <Card title="商品排行" desc="近 30 日 GMV / 预估利润">
        <table className="w-full text-sm">
          <thead>
            <tr className="border-b border-border text-left text-xs text-dim">
              <th className="px-2 py-2">#</th><th className="px-2 py-2">商品</th>
              <th className="px-2 py-2">销量</th><th className="px-2 py-2">GMV</th><th className="px-2 py-2">预估利润</th>
            </tr>
          </thead>
          <tbody>
            {(data?.top_products ?? []).map((p, i) => (
              <tr key={i} className="border-b border-border last:border-0">
                <td className="px-2 py-2 text-dim">{i + 1}</td>
                <td className="px-2 py-2 font-medium">{p.name}</td>
                <td className="px-2 py-2">{p.sold}</td>
                <td className="px-2 py-2">{fmtMoney(p.gmv_cents)}</td>
                <td className="px-2 py-2">{fmtMoney(p.profit_cents)}</td>
              </tr>
            ))}
            {(data?.top_products ?? []).length === 0 && (
              <tr><td colSpan={5} className="px-2 py-8 text-center text-sm text-dim">暂无销售数据</td></tr>
            )}
          </tbody>
        </table>
      </Card>
    </div>
  );
}
