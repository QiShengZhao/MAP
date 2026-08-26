// 平台自营店商品管理：列表 / 创建 / 编辑（含多语言）/ 上下架 / 删除
import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, EmptyState, Spinner, useAuth, type AdminCategory, type AdminProduct } from "@map/shared";
import { QueryError } from "../components/QueryError";

const LANGS = ["en", "zh-CN", "zh-TW", "ja", "ko", "de", "fr", "es", "pt", "it", "nl", "ru", "pl", "sv", "tr", "ar", "th", "vi", "id", "hi", "ms", "he"];

interface FormState {
  name: string; description: string; image_url: string; price_cents: string;
  currency: string; stock: string; safety_stock: string; weight_g: string;
  category_id: string; active: boolean; names: Record<string, string>;
  descriptions: Record<string, string>;
}

const emptyForm: FormState = {
  name: "", description: "", image_url: "", price_cents: "", currency: "USD",
  stock: "0", safety_stock: "5", weight_g: "0", category_id: "", active: true,
  names: {}, descriptions: {},
};

export function CommerceProductsPage() {
  const { admin } = useAuth();
  const qc = useQueryClient();
  const [keyword, setKeyword] = useState("");
  const [err, setErr] = useState("");
  const [editing, setEditing] = useState<AdminProduct | null>(null);
  const [form, setForm] = useState<FormState>(emptyForm);
  const [newOpen, setNewOpen] = useState(false);

  const productsQ = useQuery({
    queryKey: ["admin-products", keyword],
    queryFn: () => admin.platformProducts(),
  });
  const catsQ = useQuery({
    queryKey: ["admin-categories"],
    queryFn: () => admin.platformCategories(),
  });
  const cats = catsQ.data?.categories ?? [];
  const products = (productsQ.data?.products ?? []).filter((p) =>
    !keyword || p.name.toLowerCase().includes(keyword.toLowerCase()));

  const invalidate = () => qc.invalidateQueries({ queryKey: ["admin-products"] });
  const onErr = (e: unknown) => setErr(e instanceof ApiClientError ? e.message : "操作失败");

  const save = useMutation({
    mutationFn: () => {
      const body: Partial<AdminProduct> = {
        name: form.name, description: form.description, image_url: form.image_url,
        price_cents: Number(form.price_cents), currency: form.currency,
        weight_g: Number(form.weight_g), category_id: form.category_id,
        active: form.active,
        names: Object.fromEntries(Object.entries(form.names).filter(([, v]) => v)),
        descriptions: Object.fromEntries(Object.entries(form.descriptions).filter(([, v]) => v)),
      };
      if (!editing || editing.stock_source !== "sku") {
        body.stock = Number(form.stock);
        body.safety_stock = Number(form.safety_stock);
      }
      return editing
        ? admin.updatePlatformProduct(editing.id, body)
        : admin.createPlatformProduct(body);
    },
    onSuccess: () => { setErr(""); setNewOpen(false); setEditing(null); invalidate(); },
    onError: onErr,
  });
  const toggleActive = useMutation({
    mutationFn: (p: AdminProduct) => admin.updatePlatformProduct(p.id, { active: !p.active }),
    onSuccess: () => { setErr(""); invalidate(); },
    onError: onErr,
  });
  const del = useMutation({
    mutationFn: (p: AdminProduct) => admin.deletePlatformProduct(p.id),
    onSuccess: () => { setErr(""); invalidate(); },
    onError: onErr,
  });

  const openEdit = (p: AdminProduct) => {
    setEditing(p);
    setForm({
      name: p.name, description: p.description, image_url: p.image_url,
      price_cents: String(p.price_cents), currency: p.currency,
      stock: String(p.stock), safety_stock: String(p.safety_stock),
      weight_g: String(p.weight_g), category_id: p.category_id, active: p.active,
      names: { ...(p.names ?? {}) }, descriptions: { ...(p.descriptions ?? {}) },
    });
    setNewOpen(true);
  };
  const openNew = () => {
    setEditing(null);
    setForm(emptyForm);
    setNewOpen(true);
  };
  const setLang = (lang: string, field: "names" | "descriptions", value: string) =>
    setForm((f) => ({ ...f, [field]: { ...f[field], [lang]: value } }));

  const inputCls = "w-full rounded-md border border-border bg-panel px-3 py-1.5 text-sm outline-none focus:border-accent";

  return (
    <div className="mx-auto max-w-6xl overflow-y-auto p-6">
      <div className="mb-4 flex items-center justify-between">
        <div>
          <h2 className="mb-1 text-lg font-semibold">平台商品</h2>
          <p className="text-sm text-dim">平台自营店商品 · 上架 / 多语言 / 编辑</p>
        </div>
        <Button onClick={openNew}>新建商品</Button>
      </div>
      {err && <p className="mb-3 text-sm text-err">{err}</p>}
      {catsQ.isError && <div className="mb-3"><QueryError error={catsQ.error} onRetry={() => catsQ.refetch()} label="商品分类加载失败" /></div>}
      <div className="mb-4 flex flex-wrap items-center gap-2">
        <input className={`${inputCls} min-w-[220px]`} placeholder="按名称搜索"
          value={keyword} onChange={(e) => setKeyword(e.target.value)} />
      </div>

      {productsQ.isLoading ? (
        <div className="flex justify-center py-10"><Spinner /></div>
      ) : productsQ.isError ? (
        <QueryError error={productsQ.error} onRetry={() => productsQ.refetch()} label="商品数据加载失败" />
      ) : products.length === 0 ? (
        <EmptyState title="暂无商品" hint="点击右上角「新建商品」开始铺货" />
      ) : (
        <div className="overflow-hidden rounded-lg border border-border">
          <table className="w-full text-sm">
            <thead>
              <tr>
                <th className="px-4 py-3 text-left">商品</th>
                <th className="px-4 py-3 text-left">售价</th>
                <th className="px-4 py-3 text-left">库存</th>
                <th className="px-4 py-3 text-left">分类</th>
                <th className="px-4 py-3 text-left">状态</th>
                <th className="px-4 py-3 text-left">操作</th>
              </tr>
            </thead>
            <tbody>
              {products.map((p) => {
                const cat = cats.find((c) => c.id === p.category_id);
                return (
                  <tr key={p.id} className="border-t border-border/60">
                    <td className="px-4 py-3">
                      <div className="flex items-center gap-2">
                        {p.image_url
                          ? <img src={p.image_url} alt="" className="h-8 w-8 rounded object-cover" />
                          : <span className="flex h-8 w-8 items-center justify-center rounded bg-surface text-dim">📦</span>}
                        <span className="font-medium">{p.name}</span>
                      </div>
                    </td>
                    <td className="px-4 py-3">{p.price_cents ? `$${(p.price_cents / 100).toFixed(2)}` : "—"}</td>
                    <td className="px-4 py-3">
                      <span className={p.low_stock ? "text-warn" : ""}>{p.stock}</span>
                      <span className="ml-1 text-xs text-dim">{p.stock_source === "sku" ? `SKU · ${p.active_variant_count}` : "SPU"}</span>
                    </td>
                    <td className="px-4 py-3 text-dim">{cat?.name ?? "未分类"}</td>
                    <td className="px-4 py-3">
                      <button
                        className={`rounded-full px-2 py-0.5 text-xs ${p.active ? "bg-ok/15 text-ok" : "bg-surface text-dim"}`}
                        onClick={() => toggleActive.mutate(p)}>
                        {p.active ? "在售" : "下架"}
                      </button>
                    </td>
                    <td className="px-4 py-3">
                      <span className="flex flex-wrap gap-2">
                        <button className="text-accent hover:underline" onClick={() => openEdit(p)}>编辑</button>
                        <button className="text-err hover:underline"
                          onClick={() => { if (confirm(`删除「${p.name}」？`)) del.mutate(p); }}>删除</button>
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {newOpen && (
        <div className="fixed inset-0 z-30 animate-fade-in bg-black/40" onClick={() => { setNewOpen(false); setEditing(null); }}>
          <div className="absolute inset-y-0 right-0 flex max-h-full w-full animate-slide-in-right flex-col rounded-l-[20px] border border-border/60 bg-white/85 shadow-2xl backdrop-blur-2xl max-w-xl" onClick={(e) => e.stopPropagation()}>
            <header className="flex shrink-0 items-center justify-between px-6 py-4">
              <h3 className="text-sm font-semibold">{editing ? `编辑 · ${editing.name}` : "新建商品"}</h3>
              <button onClick={() => { setNewOpen(false); setEditing(null); }} className="flex h-7 w-7 items-center justify-center rounded-full text-dim hover:bg-surface hover:text-text">✕</button>
            </header>
            <div className="flex-1 overflow-y-auto px-6 pb-6">
              <div className="grid grid-cols-2 gap-3">
                <label className="col-span-2 block text-xs text-dim">商品名 *
                  <input className={inputCls} value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} />
                </label>
                <label className="block text-xs text-dim">售价（分）*
                  <input type="number" className={inputCls} value={form.price_cents}
                    onChange={(e) => setForm({ ...form, price_cents: e.target.value })} />
                </label>
                <label className="block text-xs text-dim">币种
                  <select className={inputCls} value={form.currency}
                    onChange={(e) => setForm({ ...form, currency: e.target.value })}>
                    {["USD", "EUR", "JPY", "GBP", "HKD", "CNY"].map((c) => <option key={c}>{c}</option>)}
                  </select>
                </label>
                <label className="block text-xs text-dim">分类 *
                  <select className={inputCls} value={form.category_id}
                    onChange={(e) => setForm({ ...form, category_id: e.target.value })}>
                    <option value="">未分类</option>
                    {cats.map((c: AdminCategory) => <option key={c.id} value={c.id}>{c.name}</option>)}
                  </select>
                </label>
                <label className="block text-xs text-dim">库存
                  <input type="number" className={inputCls} value={form.stock}
                    disabled={editing?.stock_source === "sku"}
                    onChange={(e) => setForm({ ...form, stock: e.target.value })} />
                  {editing?.stock_source === "sku" && <span className="mt-1 block text-[11px] text-dim">库存由 {editing.active_variant_count} 个在售 SKU 维护，请在电商工作台调整 SKU。</span>}
                </label>
                <label className="block text-xs text-dim">安全库存
                  <input type="number" className={inputCls} value={form.safety_stock}
                    disabled={editing?.stock_source === "sku"}
                    onChange={(e) => setForm({ ...form, safety_stock: e.target.value })} />
                </label>
                <label className="block text-xs text-dim">重量（g）
                  <input type="number" className={inputCls} value={form.weight_g}
                    onChange={(e) => setForm({ ...form, weight_g: e.target.value })} />
                </label>
                <label className="col-span-2 block text-xs text-dim">主图 URL
                  <input className={inputCls} value={form.image_url}
                    onChange={(e) => setForm({ ...form, image_url: e.target.value })} />
                </label>
                <label className="col-span-2 block text-xs text-dim">描述（默认语言）
                  <textarea rows={2} className={inputCls} value={form.description}
                    onChange={(e) => setForm({ ...form, description: e.target.value })} />
                </label>
                <div className="col-span-2 flex items-center gap-2 text-xs text-dim">
                  <input type="checkbox" checked={form.active}
                    onChange={(e) => setForm({ ...form, active: e.target.checked })} />
                  上架（在售）
                </div>
                <div className="col-span-2">
                  <div className="mb-1 text-xs text-dim">多语言（可选，仅填需要覆盖的语种）</div>
                  <details className="rounded-lg border border-border">
                    <summary className="cursor-pointer px-3 py-2 text-xs text-dim">展开 22 语种编辑</summary>
                    <div className="max-h-72 overflow-y-auto p-3">
                      {LANGS.map((l) => (
                        <div key={l} className="mb-2">
                          <div className="mb-0.5 text-[11px] text-dim">{l}</div>
                          <input className={inputCls} placeholder="标题"
                            value={form.names[l] ?? ""} onChange={(e) => setLang(l, "names", e.target.value)} />
                          <textarea rows={1} className={`${inputCls} mt-1`} placeholder="描述"
                            value={form.descriptions[l] ?? ""} onChange={(e) => setLang(l, "descriptions", e.target.value)} />
                        </div>
                      ))}
                    </div>
                  </details>
                </div>
              </div>
              <div className="mt-4 flex justify-end gap-2">
                <Button variant="ghost" onClick={() => { setNewOpen(false); setEditing(null); }}>取消</Button>
                <Button disabled={!form.name.trim() || save.isPending}
                  onClick={() => save.mutate()}>{save.isPending ? "保存中…" : "保存"}</Button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
