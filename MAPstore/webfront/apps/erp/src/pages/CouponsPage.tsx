import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi, type ShopCoupon } from "../api";
import { Badge, Card, Field, Modal, PageHeader, Table, fmtMoney, fmtTime, inputCls, selectCls, useToast } from "../components/ui";

interface CouponForm { code: string; kind: "percent" | "fixed"; value: string; min: string; maxUses: string; expires: string; active: boolean }
const empty: CouponForm = { code: "", kind: "percent", value: "10", min: "0", maxUses: "0", expires: "", active: true };

export function CouponsPage({ scope = "shop" }: { scope?: "shop" | "platform" }) {
  const { api } = useAuth();
  const couponBase = scope === "platform" ? "/v1/platform/coupons" : "/v1/erp/shop/coupons";
  const coupons = {
    list: () => api.get<{ coupons: ShopCoupon[] }>(couponBase),
    create: (body: Record<string, unknown>) => api.post<ShopCoupon>(couponBase, body),
    update: (id: string, body: Record<string, unknown>) => api.put<ShopCoupon>(`${couponBase}/${id}`, body),
    remove: (id: string) => api.del<{ ok: boolean }>(`${couponBase}/${id}`),
    usages: (id: string) => api.get<Awaited<ReturnType<ReturnType<typeof erpApi>["shopCouponUsages"]>>>(`${couponBase}/${id}/usages`),
  };
  const qc = useQueryClient();
  const toast = useToast();
  const [form, setForm] = useState<CouponForm>(empty);
  const [editing, setEditing] = useState<ShopCoupon | null>(null);
  const [formOpen, setFormOpen] = useState(false);
  const [usageId, setUsageId] = useState<string | null>(null);
  const { data, isLoading, isError, refetch } = useQuery({ queryKey: ["erp", "shop-coupons", scope], queryFn: () => coupons.list() });
  const { data: usages } = useQuery({ queryKey: ["erp", "coupon-usages", scope, usageId], queryFn: () => coupons.usages(usageId!), enabled: !!usageId });
  const error = (e: unknown, fallback: string) => toast.err(e instanceof ApiClientError ? e.message : fallback);
  const invalidate = () => qc.invalidateQueries({ queryKey: ["erp", "shop-coupons", scope] });
  const save = useMutation({
    mutationFn: () => {
      const body = { code: form.code, kind: form.kind, value: form.kind === "fixed" ? Math.round(Number(form.value) * 100) : Number(form.value), min_subtotal_cents: Math.round(Number(form.min) * 100), max_uses: Number(form.maxUses), expires_at: form.expires || null, active: form.active };
      return editing ? coupons.update(editing.id, body) : coupons.create(body);
    },
    onSuccess: () => { invalidate(); toast.ok(editing ? "优惠券已更新" : "优惠券已创建"); closeForm(); }, onError: (e) => error(e, "保存失败"),
  });
  const del = useMutation({ mutationFn: (id: string) => coupons.remove(id), onSuccess: () => { invalidate(); toast.ok("优惠券已删除"); }, onError: (e) => error(e, "删除失败") });
  const openEdit = (coupon?: ShopCoupon) => { setEditing(coupon ?? null); setFormOpen(true); setForm(coupon ? { code: coupon.code, kind: coupon.kind, value: coupon.kind === "fixed" ? String(coupon.value / 100) : String(coupon.value), min: String(coupon.min_subtotal_cents / 100), maxUses: String(coupon.max_uses), expires: coupon.expires_at?.slice(0, 19) ?? "", active: coupon.active } : empty); };
  const closeForm = () => { setEditing(null); setFormOpen(false); setForm(empty); };
  const rows = data?.coupons ?? [];
  return <div className="space-y-4">
    <PageHeader title={scope === "platform" ? "平台自营店优惠券" : "店铺优惠券"} desc={scope === "platform" ? "管理平台自营店优惠码；不代表跨商家通用券。" : "管理当前工作空间店铺的优惠码与使用记录。"} actions={<Button onClick={() => openEdit()}>＋ 新增优惠券</Button>} />
    <Card bodyClass="p-4"><div className="flex justify-end"><Button variant="ghost" onClick={() => refetch()}>刷新</Button></div></Card>
    <Table<ShopCoupon> rowKey={(c) => c.id} rows={rows} loading={isLoading} error={isError ? "优惠券加载失败" : null} onRetry={() => refetch()} empty="暂无优惠券" cols={[
      { key: "code", label: "优惠码", render: (c) => <code>{c.code}</code> },
      { key: "value", label: "优惠", render: (c) => c.kind === "percent" ? `${c.value}% OFF` : fmtMoney(c.value) },
      { key: "min", label: "门槛", render: (c) => c.min_subtotal_cents ? `满 ${fmtMoney(c.min_subtotal_cents)}` : "无门槛" },
      { key: "uses", label: "用量", render: (c) => `${c.used_count}${c.max_uses ? ` / ${c.max_uses}` : ""}` },
      { key: "expires", label: "有效期", render: (c) => c.expires_at ? fmtTime(c.expires_at) : "长期有效" },
      { key: "active", label: "状态", render: (c) => <Badge tone={c.active ? "accent" : "neutral"}>{c.active ? "生效中" : "已停用"}</Badge> },
      { key: "op", label: "操作", render: (c) => <div className="flex gap-2"><Button variant="ghost" onClick={() => setUsageId(c.id)}>明细</Button><Button variant="ghost" onClick={() => openEdit(c)}>编辑</Button><Button variant="danger" onClick={() => { if (window.confirm(`删除优惠券 ${c.code}？`)) del.mutate(c.id); }}>删除</Button></div> },
    ]} />
    <Modal open={formOpen} onClose={closeForm} title={editing ? `编辑优惠券 · ${editing.code}` : "新增优惠券"}>
      <div className="grid grid-cols-2 gap-x-3"><Field label="优惠码 *" className="col-span-2"><input className={inputCls} value={form.code} onChange={(e) => setForm({ ...form, code: e.target.value })} /></Field><Field label="类型"><select className={selectCls} value={form.kind} onChange={(e) => setForm({ ...form, kind: e.target.value as CouponForm["kind"] })}><option value="percent">百分比折扣</option><option value="fixed">固定减额</option></select></Field><Field label={form.kind === "fixed" ? "优惠值（元）" : "优惠值（%）"}><input type="number" className={inputCls} value={form.value} onChange={(e) => setForm({ ...form, value: e.target.value })} /></Field><Field label="最低消费（元）"><input type="number" className={inputCls} value={form.min} onChange={(e) => setForm({ ...form, min: e.target.value })} /></Field><Field label="限用次数"><input type="number" className={inputCls} value={form.maxUses} onChange={(e) => setForm({ ...form, maxUses: e.target.value })} /></Field><Field label="过期时间" className="col-span-2"><input className={inputCls} value={form.expires} placeholder="2026-12-31T23:59:59，留空=长期" onChange={(e) => setForm({ ...form, expires: e.target.value })} /></Field><Field label="启用"><input type="checkbox" checked={form.active} onChange={(e) => setForm({ ...form, active: e.target.checked })} /></Field></div>
      <div className="mt-4 flex justify-end gap-2"><Button variant="ghost" onClick={closeForm}>取消</Button><Button disabled={!form.code.trim() || save.isPending} onClick={() => save.mutate()}>保存</Button></div>
    </Modal>
    <Modal open={!!usageId} onClose={() => setUsageId(null)} title={`优惠券明细 · ${usages?.code ?? ""}`} width="max-w-2xl"><Table rowKey={(row) => row.order_no} rows={usages?.usages ?? []} empty="暂无使用记录" cols={[{ key: "order_no", label: "订单号" }, { key: "status", label: "状态" }, { key: "discount_cents", label: "折扣", render: (r) => `-${fmtMoney(r.discount_cents, r.currency)}` }, { key: "total_cents", label: "实付", render: (r) => fmtMoney(r.total_cents, r.currency) }, { key: "buyer_email", label: "买家" }, { key: "created_at", label: "时间", render: (r) => fmtTime(r.created_at) }]} /></Modal>
  </div>;
}
