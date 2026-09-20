import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { ApiClientError, Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi } from "../api";
import { Badge, Field, Modal, inputCls, useToast } from "../components/ui";
import { OpeningReadinessChecklist } from "../components/OpeningReadinessChecklist";
import { OpeningPolicySetup } from "../components/OpeningPolicySetup";
export function ShopProfilePage() {
  const { session } = useAuth();
  if (session?.accountType !== "merchant" && session?.accountType !== "self_operated") {
    return <p className="p-4 text-dim">请使用当前租户的商家或自营经营会话访问店铺。</p>;
  }
  return <div className="space-y-4"><OpeningReadinessChecklist key={session.tenantId} /><OpeningPolicySetup key={`policy-${session.tenantId}`} /><ShopProfileDetails /></div>;
}

function ShopProfileDetails() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [showApply, setShowApply] = useState(false);
  const [applyForm, setApplyForm] = useState({ store_name: "", store_slug: "", description: "", contact_email: "", store_names: {} as Record<string, string> });
  const { data, isPending, isError, refetch } = useQuery({
    queryKey: ["erp", "shop-profile"],
    queryFn: () => erpApi(api).erpShopProfile(),
  });
  const submitApply = useMutation({
    mutationFn: () => {
      const store_names = Object.fromEntries(
        Object.entries(applyForm.store_names).filter(([, v]) => v.trim() !== ""),
      );
      return erpApi(api).shopApply({ ...applyForm, store_names });
    },
    onSuccess: () => {
      setShowApply(false);
      qc.invalidateQueries({ queryKey: ["erp", "shop-profile"] });
      toast.ok("入驻申请已提交，等待平台审核");
    },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "提交失败"),
  });
  if (isPending) return <p className="p-4 text-dim">正在加载店铺资料…</p>;
  if (isError || !data) return <div className="p-4 text-err">店铺资料加载失败 <Button onClick={() => refetch()}>重试</Button></div>;
  const s = data.shop;
  const isPlatformShop = data.is_platform_shop;
  const statusToneOf = (st: string) =>
    st === "active" ? "accent" : st === "apply" ? "warn" : "neutral";
  const statusName = (st: string) =>
    st === "active" ? "营业中" : st === "approved" ? "待激活" : st === "apply" ? "审核中" : st === "suspended" || st === "frozen" ? "已冻结" : st === "rejected" ? "审核未通过" : "状态待核对";
  const selfShop = s && isPlatformShop;
  return (
    <div className="space-y-4">
      {selfShop ? (
        <section className="overflow-hidden rounded-2xl border border-border bg-panel">
          <div className="flex flex-wrap items-start justify-between gap-4 border-b border-border px-5 py-5">
            <div className="flex min-w-0 items-center gap-3">
              <div className="flex h-11 w-11 shrink-0 items-center justify-center rounded-xl bg-accent/10 text-lg font-semibold text-accent">M</div>
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="truncate text-lg font-semibold text-main">{s.store_name}</h2>
                  <Badge tone="accent">自营店</Badge>
                </div>
                <p className="mt-1 text-sm text-dim">平台自营商城，由当前经营账号统一管理</p>
              </div>
            </div>
            <div className="flex flex-wrap items-center gap-2">
              <Badge tone={statusToneOf(s.status)}>{statusName(s.status)}</Badge>
              {data.frontend_visible && <a className="rounded-lg border border-border px-3 py-2 text-sm font-medium text-accent hover:bg-accent/5" href={data.storefront_url} target="_blank" rel="noreferrer">查看商城店铺 ↗</a>}
            </div>
          </div>
          <div className="grid grid-cols-2 divide-x divide-y divide-border sm:grid-cols-4 sm:divide-y-0">
            <div className="p-4"><p className="text-xs text-dim">经营身份</p><p className="mt-1 font-medium text-main">平台自营</p></div>
            <div className="p-4"><p className="text-xs text-dim">平台抽成</p><p className="mt-1 font-medium text-main">{Number.isFinite(s.commission_rate_bps) ? `${(s.commission_rate_bps / 100).toFixed(2)}%` : "待核对"}</p></div>
            <div className="p-4"><p className="text-xs text-dim">前台状态</p><p className="mt-1 font-medium text-main">{data.frontend_visible ? "公开可见" : "暂不可见"}</p></div>
            <div className="p-4"><p className="text-xs text-dim">商品状态</p><p className="mt-1 font-medium text-main">{data.product_active}/{data.product_total} 在售</p></div>
          </div>
          <div className="flex flex-wrap items-center gap-x-5 gap-y-2 bg-canvas px-5 py-3 text-sm">
            <span className="text-dim">店铺地址 <span className="font-mono text-main">/shop/{s.store_slug}</span></span>
            <Link className="font-medium text-accent hover:underline" to="/stock?tab=products">管理商品与 SKU</Link>
            <Link className="font-medium text-accent hover:underline" to="/settings?section=sop">打开 SOP 中心</Link>
            {!data.frontend_visible && <span className="text-warn">{data.hint}</span>}
          </div>
        </section>
      ) : (
        <div className="flex flex-wrap items-center gap-x-3 gap-y-1 rounded-xl border border-border bg-panel px-4 py-3 text-sm">
          <span className="text-xs text-dim">店铺状态</span>
          {s ? (
            <>
              <Badge tone={statusToneOf(s.status)}>{statusName(s.status)}</Badge>
              <span className="font-medium">{s.store_name}</span>
              <span className="text-xs text-dim">平台抽成 {Number.isFinite(s.commission_rate_bps) ? `${(s.commission_rate_bps / 100).toFixed(2)}%` : "待核对"}</span>
              {data.frontend_visible ? <a className="text-accent hover:underline" href={data.storefront_url} target="_blank" rel="noreferrer">查看前台店铺 ↗</a> : <span className="text-xs text-dim">· 商品前台不可见（{data.hint}）</span>}
            </>
          ) : <><span className="text-dim">{data.hint}</span><Button variant="ghost" onClick={() => setShowApply(true)}>申请入驻</Button></>}
          <span className="ml-auto text-xs text-dim">商品 {data.product_active}/{data.product_total} 在售</span>
        </div>
      )}

      <Modal open={showApply} onClose={() => setShowApply(false)} title="申请入驻开店">
        <div className="space-y-3">
          <Field label="店铺名称 *"><input className={inputCls} value={applyForm.store_name} onChange={(e) => setApplyForm({ ...applyForm, store_name: e.target.value })} placeholder="如 Acme Industrial Parts" /></Field>
          <Field label="店铺 slug（前台链接 /shop/xxx）"><input className={inputCls} value={applyForm.store_slug} onChange={(e) => setApplyForm({ ...applyForm, store_slug: e.target.value })} placeholder="acme-parts（留空自动生成）" /></Field>
          <Field label="店铺简介"><textarea className={inputCls} rows={2} value={applyForm.description} onChange={(e) => setApplyForm({ ...applyForm, description: e.target.value })} placeholder="主营品类、目标市场…" /></Field>
          <details className="col-span-2 rounded-lg border border-border px-3 py-2">
            <summary className="cursor-pointer text-xs text-dim">多语言店铺名（22 语，仅填需要覆盖的）</summary>
            <div className="mt-2 grid max-h-64 grid-cols-2 gap-2 overflow-y-auto">
              {["en", "zh-CN", "zh-TW", "ja", "ko", "de", "fr", "es", "pt", "it", "nl", "ru", "pl", "sv", "tr", "ar", "th", "vi", "id", "hi", "ms", "he"].map((l) => (
                <label key={l} className="block text-[11px] text-dim">{l}
                  <input className={inputCls} value={applyForm.store_names[l] ?? ""}
                    onChange={(e) => setApplyForm({ ...applyForm, store_names: { ...applyForm.store_names, [l]: e.target.value } })} />
                </label>
              ))}
            </div>
          </details>
          <Field label="联系邮箱"><input className={inputCls} value={applyForm.contact_email} onChange={(e) => setApplyForm({ ...applyForm, contact_email: e.target.value })} placeholder="seller@example.com" /></Field>
        </div>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="ghost" onClick={() => setShowApply(false)}>取消</Button>
          <Button disabled={!applyForm.store_name || submitApply.isPending} onClick={() => submitApply.mutate()}>
            {submitApply.isPending ? "提交中…" : "提交申请"}
          </Button>
        </div>
      </Modal>
    </div>
  );
}
