import { useMemo, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import {
  erpApi, type FulfillmentRule, type FulfillmentRuleConditions,
} from "../api";
import {
  Badge, Card, Modal, PageHeader, Table, inputCls, selectCls, useToast,
} from "../components/ui";

type Draft = {
  name: string; priority: string; enabled: boolean;
  countries: string; currencies: string; productIds: string; skus: string;
  minTotal: string; maxTotal: string; minQty: string; maxQty: string;
  carrierId: string; warehouseId: string;
};

const EMPTY: Draft = {
  name: "", priority: "100", enabled: true,
  countries: "", currencies: "", productIds: "", skus: "",
  minTotal: "", maxTotal: "", minQty: "", maxQty: "",
  carrierId: "", warehouseId: "",
};

const csv = (value: string) => Array.from(new Set(
  value.split(",").map((part) => part.trim()).filter(Boolean),
));

function conditionsFromDraft(draft: Draft): FulfillmentRuleConditions {
  const conditions: FulfillmentRuleConditions = {};
  if (csv(draft.countries).length) conditions.countries = csv(draft.countries).map((v) => v.toUpperCase());
  if (csv(draft.currencies).length) conditions.currencies = csv(draft.currencies).map((v) => v.toUpperCase());
  if (csv(draft.productIds).length) conditions.product_ids = csv(draft.productIds);
  if (csv(draft.skus).length) conditions.variant_skus = csv(draft.skus);
  if (draft.minTotal) conditions.min_total_cents = Math.round(Number(draft.minTotal) * 100);
  if (draft.maxTotal) conditions.max_total_cents = Math.round(Number(draft.maxTotal) * 100);
  if (draft.minQty) conditions.min_item_qty = Number(draft.minQty);
  if (draft.maxQty) conditions.max_item_qty = Number(draft.maxQty);
  return conditions;
}

function draftFromRule(rule: FulfillmentRule): Draft {
  const c = rule.conditions;
  return {
    name: rule.name, priority: String(rule.priority), enabled: rule.enabled,
    countries: c.countries?.join(", ") ?? "",
    currencies: c.currencies?.join(", ") ?? "",
    productIds: c.product_ids?.join(", ") ?? "",
    skus: c.variant_skus?.join(", ") ?? "",
    minTotal: c.min_total_cents == null ? "" : String(c.min_total_cents / 100),
    maxTotal: c.max_total_cents == null ? "" : String(c.max_total_cents / 100),
    minQty: c.min_item_qty == null ? "" : String(c.min_item_qty),
    maxQty: c.max_item_qty == null ? "" : String(c.max_item_qty),
    carrierId: rule.carrier_id, warehouseId: rule.warehouse_id,
  };
}

function conditionSummary(rule: FulfillmentRule) {
  const c = rule.conditions;
  const parts: string[] = [];
  if (c.countries?.length) parts.push(`国家 ${c.countries.join("/")}`);
  if (c.currencies?.length) parts.push(`币种 ${c.currencies.join("/")}`);
  if (c.min_total_cents != null) parts.push(`金额 ≥ ${(c.min_total_cents / 100).toFixed(2)}`);
  if (c.max_total_cents != null) parts.push(`金额 ≤ ${(c.max_total_cents / 100).toFixed(2)}`);
  if (c.min_item_qty != null) parts.push(`件数 ≥ ${c.min_item_qty}`);
  if (c.max_item_qty != null) parts.push(`件数 ≤ ${c.max_item_qty}`);
  if (c.product_ids?.length) parts.push(`${c.product_ids.length} 个指定商品`);
  if (c.variant_skus?.length) parts.push(`${c.variant_skus.length} 个指定 SKU`);
  return parts.join(" · ") || "全部待发货订单";
}

export function FulfillmentRulesPage() {
  const { api } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const [editing, setEditing] = useState<FulfillmentRule | null | undefined>(undefined);
  const [draft, setDraft] = useState<Draft>(EMPTY);
  const [deleting, setDeleting] = useState<FulfillmentRule | null>(null);
  const [previewOrderId, setPreviewOrderId] = useState("");
  const [previewResult, setPreviewResult] = useState<FulfillmentRule | null | undefined>(undefined);

  const rules = useQuery({
    queryKey: ["erp", "fulfillment-rules"],
    queryFn: () => erpApi(api).fulfillmentRules(),
  });
  const carriers = useQuery({
    queryKey: ["erp", "carriers"], queryFn: () => erpApi(api).carriers(),
  });
  const warehouses = useQuery({
    queryKey: ["erp", "warehouses"], queryFn: () => erpApi(api).warehouses(),
  });
  const carrierNames = useMemo(() => new Map(
    (carriers.data?.carriers ?? []).map((row) => [row.id, row.name]),
  ), [carriers.data]);
  const warehouseNames = useMemo(() => new Map(
    (warehouses.data?.warehouses ?? []).map((row) => [row.id, row.name]),
  ), [warehouses.data]);

  const error = (cause: unknown, fallback: string) => toast.err(
    cause instanceof ApiClientError || cause instanceof Error ? cause.message : fallback,
  );
  const closeEditor = () => { setEditing(undefined); setDraft(EMPTY); };
  const save = useMutation({
    mutationFn: () => {
      const payload = {
        name: draft.name.trim(), priority: Number(draft.priority),
        enabled: draft.enabled, conditions: conditionsFromDraft(draft),
        carrier_id: draft.carrierId, warehouse_id: draft.warehouseId,
      };
      if (!payload.name) throw new Error("请填写规则名称");
      if (!payload.carrier_id && !payload.warehouse_id) throw new Error("至少选择承运商或仓库");
      return editing
        ? erpApi(api).updateFulfillmentRule(editing.id, payload)
        : erpApi(api).createFulfillmentRule(payload);
    },
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["erp", "fulfillment-rules"] });
      toast.ok(editing ? "规则已更新；已有批次仍保留原分配" : "履约规则已创建");
      closeEditor();
    },
    onError: (cause) => error(cause, "规则保存失败"),
  });
  const toggle = useMutation({
    mutationFn: (rule: FulfillmentRule) => erpApi(api).updateFulfillmentRule(
      rule.id, { enabled: !rule.enabled },
    ),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["erp", "fulfillment-rules"] }),
    onError: (cause) => error(cause, "规则状态更新失败"),
  });
  const remove = useMutation({
    mutationFn: (rule: FulfillmentRule) => erpApi(api).deleteFulfillmentRule(rule.id),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["erp", "fulfillment-rules"] });
      setDeleting(null); toast.ok("规则已删除；历史批次分配未改变");
    },
    onError: (cause) => error(cause, "规则删除失败"),
  });
  const preview = useMutation({
    mutationFn: () => erpApi(api).previewFulfillmentRule(previewOrderId.trim()),
    onSuccess: (result) => setPreviewResult(result.rule),
    onError: (cause) => error(cause, "规则预览失败"),
  });

  const openNew = () => { setDraft(EMPTY); setEditing(null); };
  const openEdit = (rule: FulfillmentRule) => {
    setDraft(draftFromRule(rule)); setEditing(rule);
  };
  const set = <K extends keyof Draft>(key: K, value: Draft[K]) =>
    setDraft((current) => ({ ...current, [key]: value }));

  return (
    <div className="space-y-4">
      <PageHeader
        title="订单物流与分仓规则"
        desc="优先级数字越小越先命中；所有已填写条件使用 AND 逻辑，首个命中规则生效。"
        actions={<Button variant="primary" onClick={openNew}>新建规则</Button>}
      />
      <Card title="规则预览" desc="输入当前租户的待发货订单 ID，确认实际会命中哪条规则。">
        <div className="flex flex-wrap gap-2">
          <input className={`${inputCls} min-w-[280px]`} value={previewOrderId}
            onChange={(event) => { setPreviewOrderId(event.target.value); setPreviewResult(undefined); }}
            placeholder="订单 ID" />
          <Button variant="ghost" disabled={!previewOrderId.trim() || preview.isPending}
            onClick={() => preview.mutate()}>{preview.isPending ? "匹配中…" : "预览命中"}</Button>
          {previewResult !== undefined && (
            previewResult
              ? <span className="self-center text-sm text-ok">命中：{previewResult.name}</span>
              : <span className="self-center text-sm text-dim">未命中，将按地区、优先级和库存动态选仓</span>
          )}
        </div>
      </Card>
      <Card bodyClass="p-0" title="规则列表"
        desc="命中决定会固化到履约批次；之后修改规则不会改变已进入仓库作业的批次。">
        <Table<FulfillmentRule>
          rowKey={(rule) => rule.id}
          loading={rules.isLoading}
          error={rules.isError ? "规则加载失败" : null}
          onRetry={() => rules.refetch()}
          empty="暂无规则；未配置时会按目的地区域、仓库优先级和整包可用库存自动选仓。"
          rows={rules.data?.rules ?? []}
          cols={[
            { key: "priority", label: "优先级", render: (rule) => rule.priority },
            { key: "name", label: "规则", render: (rule) => <div><p className="font-medium">{rule.name}</p><p className="mt-1 text-xs text-dim">{conditionSummary(rule)}</p></div> },
            { key: "action", label: "分配动作", render: (rule) => <div className="text-sm"><p>物流：{carrierNames.get(rule.carrier_id) ?? "不指定"}</p><p className="mt-1 text-dim">仓库：{warehouseNames.get(rule.warehouse_id) ?? "动态选仓"}</p></div> },
            { key: "status", label: "状态", render: (rule) => <Badge tone={rule.enabled ? "accent" : "neutral"}>{rule.enabled ? "启用" : "停用"}</Badge> },
            { key: "actions", label: "操作", render: (rule) => <div className="flex flex-wrap gap-2"><Button variant="ghost" onClick={() => openEdit(rule)}>编辑</Button><Button variant="ghost" disabled={toggle.isPending} onClick={() => toggle.mutate(rule)}>{rule.enabled ? "停用" : "启用"}</Button><Button variant="ghost" onClick={() => setDeleting(rule)}>删除</Button></div> },
          ]}
        />
      </Card>

      <Modal open={editing !== undefined} onClose={closeEditor}
        title={editing ? "编辑履约规则" : "新建履约规则"} width="max-w-3xl">
        <div className="grid gap-4 text-sm md:grid-cols-2">
          <label>规则名称<input className={`${inputCls} mt-1`} value={draft.name} onChange={(e) => set("name", e.target.value)} /></label>
          <label>优先级<input className={`${inputCls} mt-1`} type="number" min="0" value={draft.priority} onChange={(e) => set("priority", e.target.value)} /></label>
          <label>国家（逗号分隔）<input className={`${inputCls} mt-1`} value={draft.countries} onChange={(e) => set("countries", e.target.value)} placeholder="US, CA, SG" /></label>
          <label>币种（逗号分隔）<input className={`${inputCls} mt-1`} value={draft.currencies} onChange={(e) => set("currencies", e.target.value)} placeholder="USD, SGD" /></label>
          <label>最低订单金额<input className={`${inputCls} mt-1`} type="number" min="0" step="0.01" value={draft.minTotal} onChange={(e) => set("minTotal", e.target.value)} /></label>
          <label>最高订单金额<input className={`${inputCls} mt-1`} type="number" min="0" step="0.01" value={draft.maxTotal} onChange={(e) => set("maxTotal", e.target.value)} /></label>
          <label>最低件数<input className={`${inputCls} mt-1`} type="number" min="0" value={draft.minQty} onChange={(e) => set("minQty", e.target.value)} /></label>
          <label>最高件数<input className={`${inputCls} mt-1`} type="number" min="0" value={draft.maxQty} onChange={(e) => set("maxQty", e.target.value)} /></label>
          <label className="md:col-span-2">商品 ID（逗号分隔，任一商品命中）<input className={`${inputCls} mt-1`} value={draft.productIds} onChange={(e) => set("productIds", e.target.value)} /></label>
          <label className="md:col-span-2">SKU（逗号分隔，任一 SKU 命中）<input className={`${inputCls} mt-1`} value={draft.skus} onChange={(e) => set("skus", e.target.value)} /></label>
          <label>分配承运商<select className={`${selectCls} mt-1 w-full`} value={draft.carrierId} onChange={(e) => set("carrierId", e.target.value)}><option value="">不指定</option>{(carriers.data?.carriers ?? []).filter((row) => row.is_active).map((row) => <option key={row.id} value={row.id}>{row.name}（{row.code}）</option>)}</select></label>
          <label>分配仓库<select className={`${selectCls} mt-1 w-full`} value={draft.warehouseId} onChange={(e) => set("warehouseId", e.target.value)}><option value="">动态选仓</option>{(warehouses.data?.warehouses ?? []).filter((row) => row.active).map((row) => <option key={row.id} value={row.id}>{row.name}（{row.region || "未设区域"}）</option>)}</select></label>
          <label className="flex items-center gap-2 md:col-span-2"><input type="checkbox" checked={draft.enabled} onChange={(e) => set("enabled", e.target.checked)} />保存后立即启用</label>
        </div>
        <div className="mt-5 flex justify-end gap-2"><Button variant="ghost" onClick={closeEditor}>取消</Button><Button variant="primary" disabled={save.isPending} onClick={() => save.mutate()}>{save.isPending ? "保存中…" : "保存规则"}</Button></div>
      </Modal>

      <Modal open={!!deleting} onClose={() => setDeleting(null)} title="删除履约规则" width="max-w-md">
        <p className="text-sm">确定删除“{deleting?.name}”吗？历史批次保留已固化的物流与仓库分配，新批次将不再使用此规则。</p>
        <div className="mt-5 flex justify-end gap-2"><Button variant="ghost" onClick={() => setDeleting(null)}>取消</Button><Button variant="primary" disabled={remove.isPending} onClick={() => deleting && remove.mutate(deleting)}>{remove.isPending ? "删除中…" : "确认删除"}</Button></div>
      </Modal>
    </div>
  );
}
