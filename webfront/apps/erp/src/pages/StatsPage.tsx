import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Button, useAuth } from "@map/shared";
import { erpApi } from "../api";
import { Card, PageHeader, Stat, fmtMoney } from "../components/ui";

export function StatsPage() {
  const { api } = useAuth();
  const [question, setQuestion] = useState("");
  const { data } = useQuery({ queryKey: ["erp", "stats"], queryFn: () => erpApi(api).statsOverview() });
  const ask = useMutation({ mutationFn: (q: string) => erpApi(api).statsAsk(q) });

  return (
    <div className="space-y-4">
      <PageHeader title="数据统计" desc="销售/利润指标 + Agent 自然语言问数" />
      <div className="grid grid-cols-3 gap-4">
        <Stat label="30 日销量" value={data?.sold_30d ?? 0} />
        <Stat label="30 日 GMV" value={fmtMoney(data?.gmv_cents ?? 0)} />
        <Stat label="30 日预估利润" value={fmtMoney(data?.profit_cents ?? 0)} />
      </div>

      <Card title="🤖 自然语言问数" desc="Agent 基于实时销售数据分析回答；不可用时自动降级">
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
