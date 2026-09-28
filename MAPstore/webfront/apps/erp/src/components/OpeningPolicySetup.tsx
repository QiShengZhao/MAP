import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { Button } from "@shop/shared";
import { useCommerceAuth } from "../commerceAuth";
import { canEditOwnStorefront } from "../storefront/permissions";
import { storefrontEditorApi } from "../storefront/api";
import { inputCls } from "./ui";

export function OpeningPolicySetup() {
  const { api, session } = useCommerceAuth();
  const cache = useQueryClient();
  const [form, setForm] = useState({ code: "", name: "", title: "" });
  const canEdit = canEditOwnStorefront(session);
  const pages = useQuery({ queryKey: ["erp", "opening-policy-pages", session?.tenantId],
    queryFn: () => storefrontEditorApi.pages(api), enabled: canEdit, retry: false });
  const policy = pages.data?.pages.find(page => page.slug === "returns");
  const create = useMutation({
    mutationFn: async () => {
      // Re-read before an explicit write so partial failures and concurrent
      // page creation are recoverable without creating another default site.
      const current = await storefrontEditorApi.pages(api);
      if (current.pages.some(page => page.slug === "returns")) return;
      const site = current.site ?? (await storefrontEditorApi.createSite(api, { code: form.code.trim(), name: form.name.trim() })).site;
      await storefrontEditorApi.createPage(api, { site_id: site.id, slug: "returns", title: form.title.trim(), template: "brand" });
    },
    onSuccess: async () => {
      await pages.refetch();
      await cache.invalidateQueries({ queryKey: ["erp", "opening-readiness"] });
      await cache.invalidateQueries({ queryKey: ["erp", "storefront-pages"] });
    },
  });
  return <section id="return-policy-config" className="space-y-3 rounded-xl border border-border bg-panel p-4" aria-labelledby="return-policy-heading">
    <h2 id="return-policy-heading" className="font-semibold">售后政策配置</h2>
    <p className="text-sm text-dim">使用当前站点的 returns CMS 页面。仅创建空白草稿，不代填业务条款；请在装修编辑器选择该页，添加富文本、填写政策并发布。不会修改商城静态政策页或单笔退货地址。</p>
    {!canEdit ? <p>需要当前店铺 owner/admin 配置权限。</p> : pages.isError ? <p role="alert">政策页面读取失败。<Button onClick={() => void pages.refetch()}>重试读取政策</Button></p> : pages.isPending ? <p>正在读取政策页面…</p> : policy ? <p>政策页：{policy.title}（{policy.slug}） <Link className="text-accent hover:underline" to="/store/design">打开装修编辑器配置政策</Link></p> : <form className="flex flex-wrap items-end gap-3" onSubmit={e => { e.preventDefault(); create.mutate(); }}>
      {!pages.data?.site && <><label className="text-sm">政策站点代码<input required className={inputCls} value={form.code} onChange={e => setForm({ ...form, code: e.target.value })} /></label><label className="text-sm">政策站点名称<input required className={inputCls} value={form.name} onChange={e => setForm({ ...form, name: e.target.value })} /></label></>}
      <label className="text-sm">售后政策页面标题<input required className={inputCls} value={form.title} onChange={e => setForm({ ...form, title: e.target.value })} /></label>
      <Button type="submit" disabled={create.isPending}>创建售后政策草稿</Button>
    </form>}
    {create.isError && <p role="alert" className="text-err">创建失败，未宣称政策已配置。请重新读取页面后重试。<Button onClick={() => void pages.refetch()}>重新读取页面</Button></p>}
  </section>;
}
