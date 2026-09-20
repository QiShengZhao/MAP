import { usePlatformCommerce } from "../platformCommerce";
// 平台博客管理：列表 + 编辑（多语言 titles/excerpts/bodies）
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, EmptyState, Spinner, type AdminBlogPost, type BlogProductReference } from "@shop/shared";
import { QueryError } from "../components/QueryError";

export function CommerceBlogPage() {
  const admin = usePlatformCommerce();
  const qc = useQueryClient();
  const [err, setErr] = useState("");
  const [editing, setEditing] = useState<AdminBlogPost | null>(null);
  const [newOpen, setNewOpen] = useState(false);
  const emptyForm = { slug: "", title: "", excerpt: "", body: "", status: "draft" as string, titles: {} as Record<string, string>, excerpts: {} as Record<string, string>, bodies: {} as Record<string, string>, productRefs: [] as BlogProductReference[] };
  const [form, setForm] = useState(emptyForm);

  const { data, isLoading, isError, error, refetch } = useQuery({
    queryKey: ["admin-blog"],
    queryFn: () => admin.platformBlogPosts(),
  });
  const posts = data?.posts ?? [];
  const invalidate = () => qc.invalidateQueries({ queryKey: ["admin-blog"] });
  const onErr = (e: unknown) => setErr(e instanceof ApiClientError ? e.message : "操作失败");

  const save = useMutation({
    mutationFn: () => {
      const body = {
        slug: form.slug.trim(), title: form.title, excerpt: form.excerpt,
        body: form.body, status: form.status,
        titles: Object.fromEntries(Object.entries(form.titles).filter(([, v]) => v)),
        excerpts: Object.fromEntries(Object.entries(form.excerpts).filter(([, v]) => v)),
        bodies: Object.fromEntries(Object.entries(form.bodies).filter(([, v]) => v)),
      };
      const post = editing
        ? admin.updatePlatformBlogPost(editing.id, body)
        : admin.createPlatformBlogPost(body);
      return post.then(async (saved) => {
        await admin.replacePlatformBlogProductReferences(saved.id, form.productRefs);
        return saved;
      });
    },
    onSuccess: () => { setErr(""); setEditing(null); setNewOpen(false); invalidate(); },
    onError: onErr,
  });
  const del = useMutation({
    mutationFn: (p: AdminBlogPost) => admin.deletePlatformBlogPost(p.id),
    onSuccess: () => { setErr(""); invalidate(); },
    onError: onErr,
  });
  const openEdit = async (p: AdminBlogPost) => {
    setEditing(p);
    setForm({
      slug: p.slug, title: p.title, excerpt: p.excerpt, body: p.body,
      status: p.status, titles: { ...p.titles }, excerpts: { ...p.excerpts }, bodies: { ...p.bodies }, productRefs: [],
    });
    try {
      const links = await admin.platformBlogProductReferences(p.id);
      setForm((current) => ({ ...current, productRefs: links.refs }));
    } catch (error) {
      onErr(error);
    }
  };
  const setLang = (field: "titles" | "excerpts" | "bodies", lang: string, value: string) =>
    setForm((f) => ({ ...f, [field]: { ...f[field], [lang]: value } }));

  const inputCls = "w-full rounded-md border border-border bg-panel px-3 py-1.5 text-sm outline-none focus:border-accent";

  return (
    <div className="mx-auto max-w-5xl overflow-y-auto p-6">
      <div className="mb-4 flex items-center justify-between">
        <div>
          <h2 className="mb-1 text-lg font-semibold">商城文章</h2>
          <p className="text-sm text-dim">购物指南与公共资讯 · 多语言</p>
        </div>
        <Button onClick={() => { setEditing(null); setNewOpen(true); setForm(emptyForm); }}>新建文章</Button>
      </div>
      {err && <p className="mb-3 text-sm text-err">{err}</p>}
      {isLoading ? (
        <div className="flex justify-center py-10"><Spinner /></div>
      ) : isError ? (
        <QueryError error={error} onRetry={() => refetch()} label="博客数据加载失败" />
      ) : posts.length === 0 ? (
        <EmptyState title="暂无文章" hint="点击右上角「新建文章」开始创作" />
      ) : (
        <div className="overflow-hidden rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead>
              <tr>
                <th className="px-4 py-3 text-left">标题</th>
                <th className="px-4 py-3 text-left">Slug</th>
                <th className="px-4 py-3 text-left">状态</th>
                <th className="px-4 py-3 text-left">操作</th>
              </tr>
            </thead>
            <tbody>
              {posts.map((p) => (
                <tr key={p.id} className="border-t border-border/60">
                  <td className="px-4 py-3 font-medium">{p.title}</td>
                  <td className="px-4 py-3 font-mono text-xs text-dim">/{p.slug}</td>
                  <td className="px-4 py-3">
                    <span className={`rounded-full px-2 py-0.5 text-xs ${p.status === "published" ? "bg-ok/15 text-ok" : "bg-yellow-500/15 text-yellow-500"}`}>
                      {p.status === "published" ? "已发布" : "草稿"}
                    </span>
                  </td>
                  <td className="px-4 py-3">
                    <span className="flex gap-2">
                      <button className="text-accent hover:underline" onClick={() => void openEdit(p)}>编辑</button>
                      <button className="text-err hover:underline"
                        onClick={() => { if (confirm(`删除「${p.title}」？`)) del.mutate(p); }}>删除</button>
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {(editing || newOpen) && (
        <div className="fixed inset-0 z-30 animate-fade-in bg-black/40" onClick={() => { setEditing(null); setNewOpen(false); }}>
          <div className="absolute inset-y-0 right-0 flex max-h-full w-full animate-slide-in-right flex-col rounded-l-[20px] border border-border/60 bg-white/85 shadow-2xl backdrop-blur-2xl max-w-2xl" onClick={(e) => e.stopPropagation()}>
            <header className="flex shrink-0 items-center justify-between px-6 py-4">
              <h3 className="text-sm font-semibold">{editing ? `编辑 · ${form.title || editing.slug}` : "新建文章"}</h3>
              <button onClick={() => { setEditing(null); setNewOpen(false); }} className="flex h-7 w-7 items-center justify-center rounded-full text-dim hover:bg-surface hover:text-text">✕</button>
            </header>
            <div className="flex-1 overflow-y-auto px-6 pb-6">
              <div className="grid grid-cols-2 gap-3">
                <label className="block text-xs text-dim">标题 *
                  <input className={inputCls} value={form.title} onChange={(e) => setForm({ ...form, title: e.target.value })} />
                </label>
                <label className="block text-xs text-dim">Slug *
                  <input className={inputCls} value={form.slug} onChange={(e) => setForm({ ...form, slug: e.target.value })} />
                </label>
                <label className="block text-xs text-dim">状态
                  <select className={inputCls} value={form.status}
                    onChange={(e) => setForm({ ...form, status: e.target.value })}>
                    <option value="draft">草稿</option>
                    <option value="published">发布</option>
                  </select>
                </label>
                <label className="col-span-2 block text-xs text-dim">摘要
                  <textarea rows={2} className={inputCls} value={form.excerpt}
                    onChange={(e) => setForm({ ...form, excerpt: e.target.value })} />
                </label>
                <label className="col-span-2 block text-xs text-dim">正文（默认语言）
                  <textarea rows={6} className={inputCls} value={form.body}
                    onChange={(e) => setForm({ ...form, body: e.target.value })} />
                </label>
                <div className="col-span-2 rounded-lg border border-border p-3">
                  <div className="flex items-center justify-between gap-3">
                    <div><p className="text-xs font-medium">文章关联商品</p><p className="mt-1 text-[11px] text-dim">仅保存服务端已验证的商家、商品与精确 SKU ID；前台读取实时价格和库存。</p></div>
                    <Button type="button" variant="ghost" onClick={() => setForm((current) => ({ ...current, productRefs: [...current.productRefs, { merchant_tenant_id: "", product_id: "", variant_id: "" }] }))}>添加</Button>
                  </div>
                  {form.productRefs.map((reference, index) => <div key={`${index}-${reference.product_id}`} className="mt-3 grid grid-cols-[1fr_1fr_1fr_auto] gap-2">
                    <input className={inputCls} aria-label="商家租户 ID" placeholder="商家租户 ID" value={reference.merchant_tenant_id} onChange={(e) => setForm((current) => ({ ...current, productRefs: current.productRefs.map((item, itemIndex) => itemIndex === index ? { ...item, merchant_tenant_id: e.target.value } : item) }))} />
                    <input className={inputCls} aria-label="商品 ID" placeholder="商品 ID" value={reference.product_id} onChange={(e) => setForm((current) => ({ ...current, productRefs: current.productRefs.map((item, itemIndex) => itemIndex === index ? { ...item, product_id: e.target.value } : item) }))} />
                    <input className={inputCls} aria-label="SKU ID" placeholder="精确 SKU ID（可选）" value={reference.variant_id} onChange={(e) => setForm((current) => ({ ...current, productRefs: current.productRefs.map((item, itemIndex) => itemIndex === index ? { ...item, variant_id: e.target.value } : item) }))} />
                    <button type="button" className="text-xs text-err hover:underline" onClick={() => setForm((current) => ({ ...current, productRefs: current.productRefs.filter((_, itemIndex) => itemIndex !== index) }))}>移除</button>
                  </div>)}
                </div>
                <details className="col-span-2 rounded-lg border border-border">
                  <summary className="cursor-pointer px-3 py-2 text-xs text-dim">多语言（22 语，仅填需要覆盖的）</summary>
                  <div className="max-h-80 overflow-y-auto p-3">
                    {["en", "zh-CN", "zh-TW", "ja", "ko", "de", "fr", "es", "pt", "it", "nl", "ru", "pl", "sv", "tr", "ar", "th", "vi", "id", "hi", "ms", "he"].map((l) => (
                      <div key={l} className="mb-3">
                        <div className="mb-0.5 text-[11px] text-dim">{l}</div>
                        <input className={inputCls} placeholder="标题" value={form.titles[l] ?? ""}
                          onChange={(e) => setLang("titles", l, e.target.value)} />
                        <input className={`${inputCls} mt-1`} placeholder="摘要" value={form.excerpts[l] ?? ""}
                          onChange={(e) => setLang("excerpts", l, e.target.value)} />
                        <textarea rows={2} className={`${inputCls} mt-1`} placeholder="正文"
                          value={form.bodies[l] ?? ""} onChange={(e) => setLang("bodies", l, e.target.value)} />
                      </div>
                    ))}
                  </div>
                </details>
              </div>
              <div className="mt-4 flex justify-end gap-2">
                <Button variant="ghost" onClick={() => { setEditing(null); setNewOpen(false); }}>取消</Button>
                <Button disabled={!form.title.trim() || !form.slug.trim() || form.productRefs.some((reference) => !reference.merchant_tenant_id.trim() || !reference.product_id.trim()) || save.isPending}
                  onClick={() => save.mutate()}>{save.isPending ? "保存中…" : "保存"}</Button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
