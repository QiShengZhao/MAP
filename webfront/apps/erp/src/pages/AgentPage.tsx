import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, useAuth } from "@map/shared";
import { erpApi, type AgentRun } from "../api";
import { Badge, Card, Field, PageHeader, Table, inputCls, statusTone, useToast } from "../components/ui";

export function AgentPage() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [form, setForm] = useState({
    source_channel: "1688", external_product_id: "", seller_id: "",
    source_url: "", title: "", description: "", price_cents: "0",
    supplier_cost_cents: "0", shipping_cost_cents: "0",
  });
  const { data, isLoading } = useQuery({
    queryKey: ["erp", "agent-runs"],
    queryFn: () => erpApi(api).agentRuns(),
  });
  const { data: adapterData } = useQuery({
    queryKey: ["erp", "agent-source-adapters"],
    queryFn: () => erpApi(api).agentSourceAdapters(),
  });
  const importProduct = useMutation({
    mutationFn: () => erpApi(api).agentSourceImport({
      ...form,
      price_cents: Number(form.price_cents),
      supplier_cost_cents: Number(form.supplier_cost_cents),
      shipping_cost_cents: Number(form.shipping_cost_cents),
      idempotency_key: `${form.source_channel}:${form.external_product_id}`,
    }),
    onSuccess: (r) => { qc.invalidateQueries({ queryKey: ["erp", "agent-runs"] }); toast.ok(`已生成草稿，等待审批（${r.warnings.length} 个提示）`); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "Agent 导入失败"),
  });
  const approve = useMutation({
    mutationFn: (id: string) => erpApi(api).approveAgentRun(id),
    onSuccess: () => { qc.invalidateQueries({ queryKey: ["erp", "agent-runs"] }); toast.ok("已审批并发布到自有 Shop"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "审批失败"),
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
        <Table<AgentRun>
          rowKey={(r) => r.id}
          cols={[
            { key: "type", label: "Agent", render: (r) => r.agent_type },
            { key: "status", label: "状态", render: (r) => <Badge tone={statusTone(r.status)}>{r.status}</Badge> },
            { key: "result", label: "结果", render: (r) => <span className="text-dim">{String(r.output?.product_id ?? r.error ?? "—")}</span> },
            { key: "op", label: "操作", render: (r) => r.status === "awaiting_approval" ? <Button variant="ghost" onClick={() => approve.mutate(r.id)}>审批并发布</Button> : <span className="text-dim">—</span> },
            { key: "created", label: "时间", render: (r) => r.created_at },
          ]}
          rows={rows}
          loading={isLoading}
          empty="暂无 Agent 执行记录"
        />
      </Card>
    </div>
  );
}
