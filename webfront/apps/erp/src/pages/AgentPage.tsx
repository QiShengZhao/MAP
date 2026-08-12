import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, useAuth } from "@map/shared";
import { erpApi, type AgentMemory, type AgentRun, type SourceSnapshot, type SupplierOffer } from "../api";
import { Badge, Card, Field, PageHeader, Table, fmtMoney, inputCls, statusTone, useToast } from "../components/ui";

export function AgentPage() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [form, setForm] = useState({
    source_channel: "1688", external_product_id: "", seller_id: "",
    source_url: "", title: "", description: "", price_cents: "0",
    supplier_cost_cents: "0", shipping_cost_cents: "0",
  });
  const [snapshotId, setSnapshotId] = useState<string | null>(null);
  const [statusFilter, setStatusFilter] = useState("");
  const [selectedRunId, setSelectedRunId] = useState<string | null>(null);
  const [offerId, setOfferId] = useState<string | null>(null);
  const { data, isLoading } = useQuery({
    queryKey: ["erp", "agent-runs", statusFilter],
    queryFn: () => erpApi(api).agentRuns(statusFilter || undefined),
  });
  const { data: adapterData } = useQuery({
    queryKey: ["erp", "agent-source-adapters"],
    queryFn: () => erpApi(api).agentSourceAdapters(),
  });
  const { data: offers } = useQuery({
    queryKey: ["erp", "agent-offers"],
    queryFn: () => erpApi(api).sourceOffers(),
  });
  const { data: snapshots } = useQuery({
    queryKey: ["erp", "agent-snapshots"],
    queryFn: () => erpApi(api).sourceSnapshots(),
  });
  const { data: memories } = useQuery({
    queryKey: ["erp", "agent-memories"],
    queryFn: () => erpApi(api).agentMemories(),
  });
  const { data: metrics } = useQuery({
    queryKey: ["erp", "agent-metrics"],
    queryFn: () => erpApi(api).agentMetrics(),
  });
  const { data: diff } = useQuery({
    queryKey: ["erp", "agent-snapshot-diff", snapshotId],
    queryFn: () => erpApi(api).sourceSnapshotDiff(snapshotId!),
    enabled: !!snapshotId,
  });
  const { data: selectedRun } = useQuery({
    queryKey: ["erp", "agent-run", selectedRunId],
    queryFn: () => erpApi(api).agentRun(selectedRunId!),
    enabled: !!selectedRunId,
  });
  const { data: priceHistory } = useQuery({
    queryKey: ["erp", "agent-offer-history", offerId],
    queryFn: () => erpApi(api).sourceOfferPriceHistory(offerId!),
    enabled: !!offerId,
  });
  const importProduct = useMutation({
    mutationFn: () => erpApi(api).agentSourceImportQueue({
      ...form,
      price_cents: Number(form.price_cents),
      supplier_cost_cents: Number(form.supplier_cost_cents),
      shipping_cost_cents: Number(form.shipping_cost_cents),
      idempotency_key: `${form.source_channel}:${form.external_product_id}`,
    }),
    onSuccess: (r) => { qc.invalidateQueries({ queryKey: ["erp", "agent-runs"] }); toast.ok(`已进入 Agent 队列（${r.status}）`); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "Agent 导入失败"),
  });
  const approve = useMutation({
    mutationFn: (id: string) => erpApi(api).approveAgentRun(id),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["erp", "agent-runs"] }); toast.ok("已审批并发布到自有 Shop"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "审批失败"),
  });
  const reject = useMutation({
    mutationFn: (id: string) => erpApi(api).rejectAgentRun(id, window.prompt("拒绝原因", "") ?? ""),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["erp", "agent-runs"] }); toast.ok("Agent 动作已拒绝"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "拒绝失败"),
  });

  const set = (key: keyof typeof form, value: string) => setForm((v) => ({ ...v, [key]: value }));
  const rows = data?.runs ?? [];
  return (
    <div className="space-y-4">
      <PageHeader title="Agent 工作台" desc="供应源商品标准化 → 合规/利润检查 → 自有 Shop 审批发布" />
      <Card title="导入供应源商品" desc="支持 1688、Alibaba、工厂和批发商；导入后不会自动上架">
        <div className="grid gap-x-3 md:grid-cols-2">
          <Field label="供应源"><select className={inputCls} value={form.source_channel} onChange={(e) => set("source_channel", e.target.value)}>{(adapterData?.adapters ?? []).map((a) => <option key={a.channel} value={a.channel}>{a.label}</option>)}</select></Field>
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
      <Card title="Agent 执行记录" desc="高风险动作必须人工审批">
        <div className="mb-3 flex items-center gap-2">
          <select className={inputCls} value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
            <option value="">全部状态</option><option value="awaiting_approval">待审批</option><option value="completed">已完成</option><option value="failed">失败</option><option value="rejected">已拒绝</option>
          </select>
          <span className="text-xs text-dim">共 {data?.total ?? 0} 次运行</span>
        </div>
        <Table<AgentRun>
          rowKey={(r) => r.id}
          cols={[
            { key: "type", label: "Agent", render: (r) => r.agent_type },
            { key: "status", label: "状态", render: (r) => <Badge tone={statusTone(r.status)}>{r.status}</Badge> },
            { key: "result", label: "建议", render: (r) => <span className={r.output?.risk === "high" ? "text-err" : "text-dim"}>{String(r.output?.recommendation ?? r.output?.product_id ?? r.error ?? "—")}</span> },
            { key: "op", label: "操作", render: (r) => <div className="flex gap-1"><Button variant="ghost" onClick={() => setSelectedRunId(r.id)}>详情</Button>{r.status === "awaiting_approval" && <><Button variant="ghost" onClick={() => approve.mutate(r.id)}>{r.agent_type.includes("fulfillment") ? "批准恢复方案" : r.agent_type.includes("replenishment") ? "审批补货" : "审批并发布"}</Button><Button variant="ghost" onClick={() => reject.mutate(r.id)}>拒绝</Button></>}</div> },
            { key: "created", label: "时间", render: (r) => r.created_at },
          ]}
          rows={rows}
          loading={isLoading}
          empty="暂无 Agent 执行记录"
        />
        {selectedRun?.run && <div className="mt-4 rounded-lg bg-surface p-4 text-sm">
          <div className="mb-3 flex items-center justify-between"><b>{selectedRun.run.intent}</b><Button variant="ghost" onClick={() => setSelectedRunId(null)}>关闭</Button></div>
          <div className="grid gap-3 md:grid-cols-3">
            <div><p className="text-xs text-dim">执行计划</p><pre className="mt-1 max-h-28 overflow-auto whitespace-pre-wrap text-xs">{JSON.stringify(selectedRun.run.plan, null, 2)}</pre></div>
            <div><p className="text-xs text-dim">输出</p><pre className="mt-1 max-h-28 overflow-auto whitespace-pre-wrap text-xs">{JSON.stringify(selectedRun.run.output, null, 2)}</pre></div>
            <div><p className="text-xs text-dim">工具动作</p><div className="mt-1 space-y-1">{selectedRun.actions.map((a) => <div key={a.id} className="flex items-center justify-between text-xs"><span>{a.tool}</span><Badge tone={statusTone(a.status)}>{a.status}</Badge></div>)}</div></div>
          </div>
          {(selectedRun.run.output as any)?.failed && (selectedRun.run.output as any).failed.length > 0 && (
            <div className="mt-2 rounded-lg bg-err/10 p-3">
              <div className="mb-1 text-xs font-semibold text-err">发布失败明细</div>
              {(selectedRun.run.output as any).failed.map((f: any, i: number) => (
                <p key={i} className="text-xs text-err">
                  {String(f.product_id ?? "").slice(0, 8)}@{f.channel}: {f.error}
                </p>
              ))}
            </div>
          )}
        </div>}
      </Card>
      <Card title="Agent 运行质量" desc="模型规划、规则降级和执行耗时">
        <div className="grid gap-2 md:grid-cols-3">
          {(metrics?.metrics ?? []).map((m) => (
            <div key={`${m.agent_type}:${m.status}`} className="rounded-lg bg-surface p-3 text-sm">
              <div className="flex items-center justify-between"><b>{m.agent_type}</b><Badge tone={statusTone(m.status)}>{m.status}</Badge></div>
              <p className="mt-2 text-xs text-dim">{m.runs} 次 · 平均 {Math.round(m.avg_duration_ms)} ms · 规则降级 {m.fallback_runs} 次</p>
            </div>
          ))}
          {(metrics?.metrics ?? []).length === 0 && <span className="text-sm text-dim">暂无运行指标</span>}
        </div>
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
          rows={(offers?.offers ?? []).slice(0, 50)}
          empty="暂无供应商报价"
        />
        {offerId && <div className="mt-3 rounded-lg bg-surface p-3 text-xs">
          <div className="mb-2 flex items-center justify-between"><b>供应商价格历史</b><Button variant="ghost" onClick={() => setOfferId(null)}>关闭</Button></div>
          <div className="space-y-1">{(priceHistory?.history ?? []).map((p) => <div key={`${p.captured_at}:${p.source_hash}`} className="flex justify-between"><span>{p.captured_at}</span><span>{fmtMoney(p.unit_cost_cents)} {p.currency}</span></div>)}</div>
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
          rows={(snapshots?.snapshots ?? []).slice(0, 30)}
          empty="暂无供应源快照"
        />
        {snapshotId && <div className="mt-3 rounded-lg bg-surface p-3 text-xs">
          <div className="mb-2 flex items-center justify-between"><b>快照差异</b><Button variant="ghost" onClick={() => setSnapshotId(null)}>关闭</Button></div>
          {diff?.previous_id ? <pre className="max-h-48 overflow-auto whitespace-pre-wrap text-dim">{JSON.stringify(diff.changes, null, 2)}</pre> : <span className="text-dim">没有更早快照</span>}
        </div>}
      </Card>
      <Card title="Agent 记忆" desc="按供应源沉淀的历史成本、交期和风险观察">
        <div className="grid gap-2 md:grid-cols-2">
          {(memories?.memories ?? []).slice(0, 10).map((m: AgentMemory) => (
            <div key={m.id} className="rounded-lg bg-surface p-3 text-xs">
              <div className="mb-1 flex items-center justify-between"><b>{m.scope_key}</b><span className="text-dim">{m.created_at}</span></div>
              <p className="text-dim">{String(m.content.supplier_cost_cents ?? "成本未知")} 分 · MOQ {String(m.content.moq ?? "—")} · 交期 {String(m.content.lead_time_days ?? "—")} 天</p>
            </div>
          ))}
          {(memories?.memories ?? []).length === 0 && <span className="text-sm text-dim">暂无 Agent 记忆</span>}
        </div>
      </Card>
    </div>
  );
}
