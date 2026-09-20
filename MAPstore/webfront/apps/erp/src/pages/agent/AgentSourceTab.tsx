import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, useAuth } from "@shop/shared";
import { Card } from "../../components/ui";
import type { SourceSnapshot, SupplierOffer } from "../../api";
import { agentApi } from "../../agentApi";
import { Badge, Field, Table, fmtMoney, inputCls, statusTone, useToast } from "../../components/ui";

export function AgentSourceTab() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [form, setForm] = useState({
    source_channel: "1688", external_product_id: "", seller_id: "",
    source_url: "", title: "", description: "", price_cents: "0",
    supplier_cost_cents: "0", shipping_cost_cents: "0",
  });
  const [snapshotId, setSnapshotId] = useState<string | null>(null);
  const [offerId, setOfferId] = useState<string | null>(null);

  const adapters = useQuery({ queryKey: ["erp", "agent-source-adapters"], queryFn: () => agentApi(api).agentSourceAdapters() });
  const offers = useQuery({ queryKey: ["erp", "agent-offers"], queryFn: () => agentApi(api).sourceOffers() });
  const snapshots = useQuery({ queryKey: ["erp", "agent-snapshots"], queryFn: () => agentApi(api).sourceSnapshots() });
  const diff = useQuery({ queryKey: ["erp", "agent-snapshot-diff", snapshotId], queryFn: () => agentApi(api).sourceSnapshotDiff(snapshotId!), enabled: !!snapshotId });
  const priceHistory = useQuery({ queryKey: ["erp", "agent-offer-history", offerId], queryFn: () => agentApi(api).sourceOfferPriceHistory(offerId!), enabled: !!offerId });

  const importProduct = useMutation({
    mutationFn: () => agentApi(api).agentSourceImportQueue({
      ...form,
      price_cents: Number(form.price_cents),
      supplier_cost_cents: Number(form.supplier_cost_cents),
      shipping_cost_cents: Number(form.shipping_cost_cents),
      idempotency_key: `${form.source_channel}:${form.external_product_id}`,
    }),
    onSuccess: (r) => { qc.invalidateQueries({ queryKey: ["erp", "agent-runs"] }); toast.ok(`已进入 Agent 队列（${r.status}）`); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "Agent 导入失败"),
  });

  const set = (key: keyof typeof form, value: string) => setForm((v) => ({ ...v, [key]: value }));

  return (
    <div className="space-y-4">
      <Card title="导入供应源商品" desc="支持 1688、Alibaba、工厂和批发商；导入后不会自动上架">
        <div className="grid gap-x-3 md:grid-cols-2">
          <Field label="供应源"><select className={inputCls} value={form.source_channel} onChange={(e) => set("source_channel", e.target.value)}>{(adapters.data?.adapters ?? []).map((a) => <option key={a.channel} value={a.channel}>{a.label}</option>)}</select></Field>
          <Field label="外部商品 ID *"><input className={inputCls} value={form.external_product_id} onChange={(e) => set("external_product_id", e.target.value)} placeholder="offer / product ID" /></Field>
          <Field label="供应商 ID"><input className={inputCls} value={form.seller_id} onChange={(e) => set("seller_id", e.target.value)} /></Field>
          <Field label="来源链接"><input className={inputCls} value={form.source_url} onChange={(e) => set("source_url", e.target.value)} placeholder="https://..." /></Field>
          <Field label="商品标题 *" className="md:col-span-2"><input className={inputCls} value={form.title} onChange={(e) => set("title", e.target.value)} /></Field>
          <Field label="商品描述" className="md:col-span-2"><textarea className={inputCls} rows={3} value={form.description} onChange={(e) => set("description", e.target.value)} /></Field>
          <Field label="Shop 售价（分）"><input type="number" min={0} className={inputCls} value={form.price_cents} onChange={(e) => set("price_cents", e.target.value)} /></Field>
          <Field label="供应商成本（分）"><input type="number" min={0} className={inputCls} value={form.supplier_cost_cents} onChange={(e) => set("supplier_cost_cents", e.target.value)} /></Field>
          <Field label="预计运费（分）"><input type="number" min={0} className={inputCls} value={form.shipping_cost_cents} onChange={(e) => set("shipping_cost_cents", e.target.value)} /></Field>
        </div>
        <Button disabled={!form.external_product_id || !form.title || importProduct.isPending} onClick={() => importProduct.mutate()}>{importProduct.isPending ? "Agent 处理中…" : "生成 Shop 草稿"}</Button>
      </Card>

      <Card title="供应商报价比较" desc="按落地成本、交期和质量查看 Agent 使用的供应源">
        <Table<SupplierOffer>
          rowKey={(o) => o.id}
          cols={[
            { key: "source", label: "来源", render: (o) => <Badge tone="neutral">{o.source_channel}</Badge> },
            { key: "seller", label: "卖家", render: (o) => o.seller_id || "—" },
            { key: "cost", label: "落地成本", render: (o) => `${fmtMoney(o.landed_cost_cents)} ${o.currency}` },
            { key: "moq", label: "MOQ", render: (o) => o.moq },
            { key: "lead", label: "交期", render: (o) => `${o.lead_time_days} 天` },
            { key: "quality", label: "质量", render: (o) => o.quality_score ? `${o.quality_score}/5` : "未评分" },
            { key: "qty", label: "供应量", render: (o) => o.available_qty },
            { key: "history", label: "价格历史", render: (o) => <Button variant="ghost" onClick={() => setOfferId(o.id)}>查看</Button> },
          ]}
          rows={(offers.data?.offers ?? []).slice(0, 50)}
          empty="暂无供应商报价"
        />
        {offerId && <div className="mt-3 rounded-lg bg-surface p-3 text-xs">
          <div className="mb-2 flex items-center justify-between"><b>供应商价格历史</b><Button variant="ghost" onClick={() => setOfferId(null)}>关闭</Button></div>
          <div className="space-y-1">{(priceHistory.data?.history ?? []).map((p) => <div key={`${p.captured_at}:${p.source_hash}`} className="flex justify-between"><span>{p.captured_at}</span><span>{fmtMoney(p.unit_cost_cents)} {p.currency}</span></div>)}</div>
        </div>}
      </Card>

      <Card title="供应源快照" desc="查看同一外部商品的价格、库存和内容变化">
        <Table<SourceSnapshot>
          rowKey={(s) => s.id}
          cols={[
            { key: "source", label: "来源", render: (s) => s.source_channel },
            { key: "external", label: "外部商品", render: (s) => <span className="font-medium">{s.external_product_id}</span> },
            { key: "seller", label: "卖家", render: (s) => s.seller_id || "—" },
            { key: "status", label: "状态", render: (s) => <Badge tone={statusTone(s.status)}>{s.status}</Badge> },
            { key: "time", label: "采集时间", render: (s) => s.captured_at },
            { key: "diff", label: "变化", render: (s) => <Button variant="ghost" onClick={() => setSnapshotId(s.id)}>查看差异</Button> },
          ]}
          rows={(snapshots.data?.snapshots ?? []).slice(0, 30)}
          empty="暂无供应源快照"
        />
        {snapshotId && <div className="mt-3 rounded-lg bg-surface p-3 text-xs">
          <div className="mb-2 flex items-center justify-between"><b>快照差异</b><Button variant="ghost" onClick={() => setSnapshotId(null)}>关闭</Button></div>
          {diff.data?.previous_id ? <pre className="max-h-48 overflow-auto whitespace-pre-wrap text-dim">{JSON.stringify(diff.data.changes, null, 2)}</pre> : <span className="text-dim">没有更早快照</span>}
        </div>}
      </Card>
    </div>
  );
}
