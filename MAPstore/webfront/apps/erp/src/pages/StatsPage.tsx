import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Button } from "@map/shared";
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

const FUNNEL_LABELS: Record<string, string> = {
  product_view: "商品浏览",
  add_to_cart: "加购",
  begin_checkout: "开始结算",
  payment_success: "支付成功",
  payment_fail: "支付失败",
};

export function StatsPage() {
  const { api } = useAuth();
  const [question, setQuestion] = useState("");
  const [days, setDays] = useState(7);
  const { data } = useQuery({ queryKey: ["erp", "stats"], queryFn: () => erpApi(api).statsOverview() });
  const { data: analytics } = useQuery({ queryKey: ["erp", "analytics", days], queryFn: () => erpApi(api).analyticsOverview(days) });
  const ask = useMutation({ mutationFn: (q: string) => erpApi(api).statsAsk(q) });

  const funnel = analytics?.buyer.funnel ?? {};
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

          <div className="rounded-lg bg-surface p-4">
            <h3 className="mb-3 text-sm font-semibold">买家端转化</h3>
            <div className="grid grid-cols-2 gap-3">
              <Stat label="买家 PV" value={analytics?.buyer.page_views ?? 0} />
              <Stat label="搜索次数" value={analytics?.buyer.searches ?? 0} />
            </div>
            <div className="mt-3 space-y-2">
              {Object.entries(FUNNEL_LABELS).map(([k, label]) => (
                <div key={k} className="flex justify-between text-sm">
                  <span className="text-dim">{label}</span>
                  <span className="font-semibold">{funnel[k] ?? 0}</span>
                </div>
              ))}
            </div>
            {(analytics?.buyer.top_searches ?? []).length > 0 && (
              <div className="mt-3">
                <p className="mb-1 text-xs text-dim">热门搜索</p>
                {analytics!.buyer.top_searches.map((s) => (
                  <span key={s.query} className="mb-2 mr-2 inline-block rounded-full bg-accent/10 px-2 py-1 text-xs">
                    {s.query} · {s.count}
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
