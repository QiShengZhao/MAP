import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@shop/shared";
import { useCommerceAuth } from "../commerceAuth";
import { erpApi, type StorefrontActivity } from "../api";

const input = "w-full rounded-lg border border-border bg-panel px-3 py-2 text-sm";
const now = new Date();
const defaultStart = new Date(now.getTime() - 60_000).toISOString().slice(0, 16);
const defaultEnd = new Date(now.getTime() + 86_400_000).toISOString().slice(0, 16);

type RuleKind = "flash" | "threshold" | "step" | "bogo" | "bundle" | "member";
type PayloadField = "off_percent" | "max_off_cents" | "min_cents" | "off_cents" | "step_cents" | "buy_qty" | "free_qty" | "tier" | "product_ids";
type ActivityForm = { name: string; kind: RuleKind; collection_handle: string; market_countries: string; requires_login: boolean; member_tiers: string; starts_at: string; ends_at: string; payload: Record<string, string> };
type FieldSpec = { key: PayloadField; label: string; help: string; type?: "number" | "text"; min?: number; max?: number; step?: number };

const ruleLabels: Record<RuleKind, string> = { flash: "限时折扣", threshold: "满额减免", step: "阶梯减免", bogo: "买赠活动", bundle: "组合优惠", member: "会员专享折扣" };
const fieldsByKind: Record<RuleKind, FieldSpec[]> = {
  flash: [
    { key: "off_percent", label: "折扣比例", help: "请输入 1 到 100 的百分比", type: "number", min: 1, max: 100 },
    { key: "max_off_cents", label: "最高优惠金额（分）", help: "可选；留空表示不设置上限", type: "number", min: 0 },
    { key: "product_ids", label: "限定商品", help: "可选；填写商品 ID，多个 ID 用逗号分隔", type: "text" },
  ],
  threshold: [
    { key: "min_cents", label: "参与门槛金额（分）", help: "达到该金额后触发", type: "number", min: 0 },
    { key: "off_cents", label: "优惠金额（分）", help: "请输入大于 0 的整数", type: "number", min: 1 },
    { key: "product_ids", label: "限定商品", help: "可选；填写商品 ID，多个 ID 用逗号分隔", type: "text" },
  ],
  step: [
    { key: "step_cents", label: "每档金额（分）", help: "每达到一档增加一次优惠", type: "number", min: 1 },
    { key: "off_cents", label: "每档优惠金额（分）", help: "请输入大于 0 的整数", type: "number", min: 1 },
    { key: "max_off_cents", label: "最高优惠金额（分）", help: "可选；留空表示不设置上限", type: "number", min: 0 },
    { key: "product_ids", label: "限定商品", help: "可选；填写商品 ID，多个 ID 用逗号分隔", type: "text" },
  ],
  bogo: [
    { key: "buy_qty", label: "购买数量", help: "每组需要购买的数量", type: "number", min: 1 },
    { key: "free_qty", label: "赠送数量", help: "每组赠送的数量", type: "number", min: 1 },
    { key: "product_ids", label: "限定商品", help: "可选；填写商品 ID，多个 ID 用逗号分隔", type: "text" },
  ],
  bundle: [
    { key: "product_ids", label: "组合商品 ID", help: "填写组合中必须同时出现的商品 ID，多个 ID 用逗号分隔", type: "text" },
    { key: "off_cents", label: "组合优惠金额（分）", help: "请输入大于 0 的整数", type: "number", min: 1 },
  ],
  member: [
    { key: "tier", label: "会员等级", help: "与结账时的会员等级精确匹配", type: "text" },
    { key: "off_percent", label: "折扣比例", help: "请输入 1 到 100 的百分比", type: "number", min: 1, max: 100 },
    { key: "max_off_cents", label: "最高优惠金额（分）", help: "可选；留空表示不设置上限", type: "number", min: 0 },
    { key: "product_ids", label: "限定商品", help: "可选；填写商品 ID，多个 ID 用逗号分隔", type: "text" },
  ],
};
const allPayloadFields = new Set<PayloadField>(["off_percent", "max_off_cents", "min_cents", "off_cents", "step_cents", "buy_qty", "free_qty", "tier", "product_ids"]);

function asText(value: unknown): string { if (Array.isArray(value)) return value.map(String).join(", "); if (value === undefined || value === null) return ""; return String(value); }
function activityPayload(row?: StorefrontActivity): ActivityForm {
  const eligibility = row?.eligibility;
  const source = row?.discount_payload && typeof row.discount_payload === "object" ? row.discount_payload : { off_percent: 10 };
  return {
    name: row?.name ?? "", kind: (row?.kind as RuleKind | undefined) ?? "flash", collection_handle: row?.collection_handle ?? "",
    market_countries: row?.market_countries?.join(", ") ?? "", requires_login: Boolean(eligibility?.requires_login), member_tiers: eligibility?.member_tiers?.join(", ") ?? "",
    starts_at: row?.starts_at?.slice(0, 16) ?? defaultStart, ends_at: row?.ends_at?.slice(0, 16) ?? defaultEnd,
    payload: Object.fromEntries(Object.entries(source).map(([key, value]) => [key, asText(value)])),
  };
}
function parsePayloadValue(key: PayloadField, value: string): string | number | string[] { if (key === "product_ids") return value.split(",").map(item => item.trim()).filter(Boolean); if (key === "tier") return value.trim(); return Number(value); }
function payloadForSave(form: ActivityForm): Record<string, unknown> {
  const visible = new Set(fieldsByKind[form.kind].map(field => field.key));
  const payload: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(form.payload)) {
    if (!value.trim()) continue;
    if (allPayloadFields.has(key as PayloadField)) payload[key] = visible.has(key as PayloadField) ? parsePayloadValue(key as PayloadField, value) : (key === "product_ids" ? parsePayloadValue(key, value) : value);
    else payload[key] = value;
  }
  return payload;
}
function validatePayload(form: ActivityForm): string | undefined {
  for (const field of fieldsByKind[form.kind]) {
    const value = form.payload[field.key]?.trim() ?? "";
    if (!value && field.key !== "product_ids" && field.key !== "max_off_cents") return `${field.label}不能为空`;
    if (field.type !== "number" || !value) continue;
    if (!/^\d+$/.test(value)) return `${field.label}必须是整数`;
    const number = Number(value);
    if (field.min !== undefined && number < field.min) return `${field.label}不能小于 ${field.min}`;
    if (field.max !== undefined && number > field.max) return `${field.label}不能大于 ${field.max}`;
  }
  return undefined;
}

export function StorefrontActivitiesPanel() {
  const { api } = useCommerceAuth();
  const client = erpApi(api);
  const qc = useQueryClient();
  const query = useQuery({ queryKey: ["erp", "storefront-activities"], queryFn: client.storefrontActivities, retry: false });
  const [editing, setEditing] = useState<StorefrontActivity | undefined>();
  const [form, setForm] = useState<ActivityForm>(activityPayload());
  const [error, setError] = useState("");
  const save = useMutation({
    mutationFn: () => {
      const payloadError = validatePayload(form); if (payloadError) throw new Error(payloadError);
      const start = new Date(form.starts_at); const end = new Date(form.ends_at);
      if (Number.isNaN(start.getTime()) || Number.isNaN(end.getTime()) || start >= end) throw new Error("开始时间必须早于结束时间");
      const body = { name: form.name.trim(), kind: form.kind, discount_payload: payloadForSave(form), collection_handle: form.collection_handle.trim(), market_countries: form.market_countries.split(",").map(item => item.trim()).filter(Boolean), requires_login: form.requires_login, member_tiers: form.member_tiers.split(",").map(item => item.trim()).filter(Boolean), starts_at: start.toISOString(), ends_at: end.toISOString(), active: true };
      return editing ? client.updateStorefrontActivity(editing.id, editing.version, body) : client.createStorefrontActivity(body);
    },
    onSuccess: () => { setError(""); setEditing(undefined); setForm(activityPayload()); void qc.invalidateQueries({ queryKey: ["erp", "storefront-activities"] }); },
    onError: reason => setError(reason instanceof Error ? reason.message : "活动保存失败；未写入任何优惠"),
  });
  const beginEdit = (row: StorefrontActivity) => { setEditing(row); setForm(activityPayload(row)); setError(""); };
  const reset = () => { setEditing(undefined); setForm(activityPayload()); setError(""); };
  const setField = <K extends keyof ActivityForm>(key: K, value: ActivityForm[K]) => setForm(current => ({ ...current, [key]: value }));
  const setPayloadField = (key: PayloadField, value: string) => setForm(current => ({ ...current, payload: { ...current.payload, [key]: value } }));
  const visibleFields = fieldsByKind[form.kind];
  const visibleKeys = new Set(visibleFields.map(field => field.key));
  const advancedPayload = Object.fromEntries(Object.entries(form.payload).filter(([key, value]) => !visibleKeys.has(key as PayloadField) && value.trim()));

  return <section aria-label="店铺活动编排" className="space-y-4 rounded-xl border border-border bg-panel p-5">
    <div className="flex flex-wrap items-start justify-between gap-3"><div><h2 className="text-lg font-semibold">店铺活动编排</h2><p className="mt-1 text-sm text-dim">配置真实商品集合、市场和优惠规则；服务端会在展示与结账时再次校验时间和资格。</p></div><Button variant="ghost" onClick={reset}>新建活动</Button></div>
    <div className="grid gap-3 md:grid-cols-2">
      <label className="text-sm">活动名称<input aria-label="活动名称" className={input} value={form.name} onChange={event => setField("name", event.target.value)} /></label>
      <label className="text-sm">商品集合<input aria-label="商品集合" className={input} placeholder="例如：sale" value={form.collection_handle} onChange={event => setField("collection_handle", event.target.value)} /><span className="mt-1 block text-xs text-dim">填写真实集合标识；保存时服务端会确认集合存在且有在售商品。</span></label>
      <label className="text-sm">优惠类型<select aria-label="优惠类型" className={input} value={form.kind} onChange={event => setField("kind", event.target.value as RuleKind)}>{(Object.keys(ruleLabels) as RuleKind[]).map(kind => <option key={kind} value={kind}>{ruleLabels[kind]}</option>)}</select></label>
      <label className="text-sm">适用国家或地区<input aria-label="适用国家或地区" className={input} placeholder="US, CA；留空表示不限制" value={form.market_countries} onChange={event => setField("market_countries", event.target.value)} /></label>
      <label className="text-sm">开始时间<input aria-label="活动开始时间" type="datetime-local" className={input} value={form.starts_at} onChange={event => setField("starts_at", event.target.value)} /></label>
      <label className="text-sm">结束时间<input aria-label="活动结束时间" type="datetime-local" className={input} value={form.ends_at} onChange={event => setField("ends_at", event.target.value)} /></label>
    </div>
    <div className="rounded-lg border border-border/70 p-4"><div><h3 className="font-medium">优惠规则</h3><p className="mt-1 text-xs text-dim">按当前优惠类型填写必要条件。金额字段沿用现有接口单位：分。</p></div><div className="mt-3 grid gap-3 md:grid-cols-2">{visibleFields.map(field => <label key={field.key} className="text-sm">{field.label}<input aria-label={field.label} type={field.type ?? "text"} min={field.min} max={field.max} step={field.step ?? (field.type === "number" ? 1 : undefined)} className={input} value={form.payload[field.key] ?? ""} onChange={event => setPayloadField(field.key, event.target.value)} /><span className="mt-1 block text-xs text-dim">{field.help}</span></label>)}</div></div>
    {Object.keys(advancedPayload).length > 0 && <aside aria-label="高级规则参数" className="rounded-lg border border-border/70 bg-panel-muted p-4"><h3 className="font-medium">高级规则参数</h3><p className="mt-1 text-xs text-dim">此活动包含当前表单未覆盖的服务端参数。它们会在保存时原样保留，不会被静默删除；如需修改，请使用对应的服务端能力。</p><pre className="mt-2 max-h-40 overflow-auto whitespace-pre-wrap break-words text-xs text-dim">{JSON.stringify(advancedPayload, null, 2)}</pre></aside>}
    <div className="flex flex-wrap items-center gap-3"><label className="text-sm"><input type="checkbox" checked={form.requires_login} onChange={event => setField("requires_login", event.target.checked)} /> 需要登录</label><label className="text-sm">会员等级<input aria-label="会员等级" className="ml-2 rounded border border-border px-2 py-1" value={form.member_tiers} onChange={event => setField("member_tiers", event.target.value)} placeholder="gold, vip" /></label><Button disabled={save.isPending} onClick={() => save.mutate()}>{save.isPending ? "保存中…" : editing ? "保存活动" : "创建活动"}</Button>{editing && <Button variant="ghost" onClick={reset}>取消编辑</Button>}</div>
    {error && <p role="alert" className="text-sm text-err">{error}</p>}
    {query.isError && <p role="alert" className="text-sm text-err">活动读取失败，未显示缓存或假数据。</p>}
    {query.isLoading && <p role="status" className="text-sm text-dim">正在读取真实活动…</p>}
    <div className="space-y-2">{(query.data?.activities ?? []).map(row => <article key={row.id} className="rounded-lg border border-border/70 p-3"><div className="flex flex-wrap items-start justify-between gap-2"><div><h3 className="font-medium">{row.name}</h3><p className="text-sm text-dim">{row.collection_handle} · {row.market_countries.join(", ") || "未限制市场"} · v{row.version}</p></div><Button variant="ghost" onClick={() => beginEdit(row)}>编辑</Button></div><p className="mt-2 text-xs text-dim">{new Date(row.starts_at).toLocaleString()} 至 {new Date(row.ends_at).toLocaleString()} · {ruleLabels[row.kind as RuleKind] ?? "服务端规则"} · 资格由服务端确认</p></article>)}</div>
  </section>;
}
