// 平台优惠券管理
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, EmptyState, Spinner, useAuth, type AdminCoupon } from "@map/shared";
import { QueryError } from "../components/QueryError";

export function CommerceCouponsPage() {
  const { admin } = useAuth();
  const qc = useQueryClient();
  const [err, setErr] = useState("");
  const [form, setForm] = useState({ code: "", kind: "percent" as "percent" | "fixed", value: "10", min_subtotal_cents: "0", max_uses: "0", active: true });

  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: ["admin-coupons"],
    queryFn: () => admin.platformCoupons(),
  });
  const coupons = data?.coupons ?? [];
  const invalidate = () => qc.invalidateQueries({ queryKey: ["admin-coupons"] });
  const onErr = (e: unknown) => setErr(e instanceof ApiClientError ? e.message : "操作失败");

  const save = useMutation({
    mutationFn: () => admin.createPlatformCoupon({
      code: form.code, kind: form.kind, value: Number(form.value),
      min_subtotal_cents: Number(form.min_subtotal_cents),
      max_uses: Number(form.max_uses), active: form.active,
    }),
    onSuccess: () => { setErr(""); setForm({ code: "", kind: "percent", value: "10", min_subtotal_cents: "0", max_uses: "0", active: true }); invalidate(); },
    onError: onErr,
  });
  const toggle = useMutation({
    mutationFn: (c: AdminCoupon) => admin.updatePlatformCoupon(c.id, { active: !c.active }),
    onSuccess: () => { setErr(""); invalidate(); },
    onError: onErr,
  });
  const del = useMutation({
    mutationFn: (c: AdminCoupon) => admin.deletePlatformCoupon(c.id),
    onSuccess: () => { setErr(""); invalidate(); },
    onError: onErr,
  });

  const inputCls = "w-full rounded-md border border-border bg-panel px-3 py-1.5 text-sm outline-none focus:border-accent";

  return (
    <div className="mx-auto max-w-4xl overflow-y-auto p-6">
      <h2 className="mb-1 text-lg font-semibold">优惠券</h2>
      <p className="mb-4 text-sm text-dim">平台优惠券 · 折扣 / 满减</p>
      {err && <p className="mb-3 text-sm text-err">{err}</p>}
      <div className="mb-4 flex flex-wrap items-end gap-3 rounded-lg border border-border p-4">
        <label className="block text-xs text-dim">券码 *
          <input className={inputCls} value={form.code}
            onChange={(e) => setForm({ ...form, code: e.target.value.toUpperCase() })} />
        </label>
        <label className="block text-xs text-dim">类型
          <select className={inputCls} value={form.kind}
            onChange={(e) => setForm({ ...form, kind: e.target.value as "percent" | "fixed" })}>
            <option value="percent">百分比折扣</option>
            <option value="fixed">固定金额</option>
          </select>
        </label>
        <label className="block text-xs text-dim">{form.kind === "percent" ? "折扣（%）" : "金额（分）"}
          <input type="number" className={inputCls} value={form.value}
            onChange={(e) => setForm({ ...form, value: e.target.value })} />
        </label>
        <label className="block text-xs text-dim">满减门槛（分）
          <input type="number" className={inputCls} value={form.min_subtotal_cents}
            onChange={(e) => setForm({ ...form, min_subtotal_cents: e.target.value })} />
        </label>
        <label className="block text-xs text-dim">上限次数（0 不限）
          <input type="number" className={inputCls} value={form.max_uses}
            onChange={(e) => setForm({ ...form, max_uses: e.target.value })} />
        </label>
        <Button disabled={!form.code.trim() || save.isPending} onClick={() => save.mutate()}>
          {save.isPending ? "保存中…" : "新增券"}
        </Button>
      </div>
      {isLoading ? (
        <div className="flex justify-center py-10"><Spinner /></div>
      ) : isError ? (
        <QueryError error={error} onRetry={() => refetch()} label="优惠券数据加载失败" />
      ) : coupons.length === 0 ? (
        <EmptyState title="暂无优惠券" hint="在上方创建第一张券" />
      ) : (
        <div className="overflow-hidden rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead>
              <tr>
                <th className="px-4 py-3 text-left">券码</th>
                <th className="px-4 py-3 text-left">面额</th>
                <th className="px-4 py-3 text-left">门槛</th>
                <th className="px-4 py-3 text-left">已用/上限</th>
                <th className="px-4 py-3 text-left">状态</th>
                <th className="px-4 py-3 text-left">操作</th>
              </tr>
            </thead>
            <tbody>
              {coupons.map((c) => (
                <tr key={c.id} className="border-t border-border/60">
                  <td className="px-4 py-3 font-mono text-xs">{c.code}</td>
                  <td className="px-4 py-3">{c.kind === "percent" ? `${c.value}%` : `$${(c.value / 100).toFixed(2)}`}</td>
                  <td className="px-4 py-3 text-dim">${(c.min_subtotal_cents / 100).toFixed(2)}</td>
                  <td className="px-4 py-3 text-dim">{c.used_count}/{c.max_uses || "∞"}</td>
                  <td className="px-4 py-3">
                    <button
                      className={`rounded-full px-2 py-0.5 text-xs ${c.active ? "bg-ok/15 text-ok" : "bg-surface text-dim"}`}
                      onClick={() => toggle.mutate(c)}>
                      {c.active ? "启用" : "停用"}
                    </button>
                  </td>
                  <td className="px-4 py-3">
                    <button className="text-err hover:underline"
                      onClick={() => { if (confirm(`删除券「${c.code}」？`)) del.mutate(c); }}>删除</button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
