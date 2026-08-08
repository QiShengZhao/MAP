import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, useAuth } from "@map/shared";
import { erpApi, type CategoryRow, type ErpProduct, type ErpVariant } from "../api";
import { Badge, Card, Field, Modal, PageHeader, Table, fmtMoney, inputCls, selectCls, useToast } from "../components/ui";

interface NewProduct { name: string; price_cents: string; currency: string; category_id: string; option_names: string; stock: string; safety_stock: string; purchase_price_cents: string; barcode: string; description: string }
interface VarForm { sku: string; options: Record<string, string>; price_cents: string; stock: string; safety_stock: string; weight_g: string; image_url: string }
const emptyNew: NewProduct = { name: "", price_cents: "0", currency: "USD", category_id: "", option_names: "", stock: "0", safety_stock: "5", purchase_price_cents: "0", barcode: "", description: "" };
const emptyVar: VarForm = { sku: "", options: {}, price_cents: "0", stock: "0", safety_stock: "5", weight_g: "0", image_url: "" };

export function ProductsPage() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [keyword, setKeyword] = useState("");
  const [lowStock, setLowStock] = useState(false);
  const [page, setPage] = useState(1);
  const pageSize = 20;
  const [detailId, setDetailId] = useState<string | null>(null);
  const [editMode, setEditMode] = useState(false);
  const [editForm, setEditForm] = useState({ name: "", price_cents: "0", currency: "USD", category_id: "", stock: "0", safety_stock: "5", weight_g: "0", description: "" });
  const [newOpen, setNewOpen] = useState(false);
  const [newForm, setNewForm] = useState<NewProduct>(emptyNew);
  const [varForm, setVarForm] = useState<VarForm>(emptyVar);
  const [editingVar, setEditingVar] = useState<ErpVariant | null>(null);
  const [uploading, setUploading] = useState(false);
  const [dragIdx, setDragIdx] = useState<number | null>(null);
  const galleryRef = useRef<HTMLInputElement>(null);
  const varImgRef = useRef<HTMLInputElement>(null);

  const qk = ["erp", "products", keyword, lowStock, page];
  const { data, isLoading, isError, refetch } = useQuery({ queryKey: qk, queryFn: () => erpApi(api).products({ keyword: keyword || undefined, low_stock_only: lowStock, page, page_size: pageSize }) });
  const { data: cats } = useQuery({ queryKey: ["erp", "categories"], queryFn: () => erpApi(api).categories() });
  const { data: detail, isLoading: detailLoading } = useQuery({
    queryKey: ["erp", "product", detailId],
    queryFn: () => erpApi(api).product(detailId!),
    enabled: !!detailId,
  });

  const invalidate = () => qc.invalidateQueries({ queryKey: ["erp"] });
  const err = (e: unknown, fb: string) => toast.err(e instanceof ApiClientError ? e.message : fb);

  // 通用上传：原生 fetch + FormData（ApiClient 仅支持 JSON body）
  async function uploadFile(path: string, file: File): Promise<string> {
    const fd = new FormData();
    fd.append("file", file);
    const token = api.accessToken();
    const res = await fetch(api.url(path), {
      method: "POST",
      headers: token ? { Authorization: `Bearer ${token}` } : {},
      body: fd,
    });
    if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail ?? "上传失败");
    return (await res.json()).url as string;
  }

  async function onGalleryFiles(files: FileList | null) {
    if (!files || files.length === 0 || !detailId) return;
    setUploading(true);
    try {
      for (const f of Array.from(files)) await uploadFile(`/v1/erp/products/${detailId}/images`, f);
      invalidate();
      toast.ok(`已上传 ${files.length} 张图片`);
    } catch (e) {
      toast.err(e instanceof Error ? e.message : "上传失败");
    } finally {
      setUploading(false);
      if (galleryRef.current) galleryRef.current.value = "";
    }
  }

  async function onVariantImage(file: File | undefined) {
    if (!file || !editingVar || !detailId) return;
    try {
      const url = await uploadFile(`/v1/erp/variants/${editingVar.id}/image`, file);
      setVarForm({ ...varForm, image_url: url });
      invalidate();
      toast.ok("规格图已上传");
    } catch (e) {
      toast.err(e instanceof Error ? e.message : "上传失败");
    }
    if (varImgRef.current) varImgRef.current.value = "";
  }

  const create = useMutation({
    mutationFn: () => erpApi(api).createProduct({
      name: newForm.name, price_cents: Number(newForm.price_cents),
      currency: newForm.currency, category_id: newForm.category_id,
      option_names: newForm.option_names.split(/[,，]/).map((s) => s.trim()).filter(Boolean),
      stock: Number(newForm.stock), safety_stock: Number(newForm.safety_stock),
      purchase_price_cents: Number(newForm.purchase_price_cents),
      barcode: newForm.barcode, description: newForm.description,
    }),
    onSuccess: (r) => { invalidate(); toast.ok(`商品已创建 ${r.id.slice(0, 8)}…`); setNewOpen(false); setNewForm(emptyNew); },
    onError: (e) => err(e, "创建失败"),
  });
  const saveVariant = useMutation({
    mutationFn: (b: Record<string, unknown>) => editingVar
      ? erpApi(api).updateVariant(detailId!, editingVar.id, b)
      : erpApi(api).createVariant(detailId!, b),
    onSuccess: () => { invalidate(); toast.ok(editingVar ? "规格已更新" : "规格已添加"); setVarForm(emptyVar); setEditingVar(null); },
    onError: (e) => err(e, "规格保存失败"),
  });
  const saveProduct = useMutation({
    mutationFn: () => erpApi(api).updateProduct(detailId!, {
      name: editForm.name, price_cents: Number(editForm.price_cents),
      currency: editForm.currency, category_id: editForm.category_id,
      stock: Number(editForm.stock), safety_stock: Number(editForm.safety_stock),
      weight_g: Number(editForm.weight_g), description: editForm.description,
    }),
    onSuccess: () => { invalidate(); toast.ok("商品信息已更新"); setEditMode(false); },
    onError: (e) => err(e, "保存失败"),
  });
  const delVariant = useMutation({
    mutationFn: (vid: string) => erpApi(api).deleteVariant(detailId!, vid),
    onSuccess: () => { invalidate(); toast.ok("规格已删除"); },
    onError: (e) => err(e, "删除失败"),
  });
  const delImage = useMutation({
    mutationFn: (iid: string) => erpApi(api).deleteProductImage(detailId!, iid),
    onSuccess: () => { invalidate(); toast.ok("图片已删除"); },
    onError: (e) => err(e, "删除失败"),
  });
  const setPrimary = useMutation({
    mutationFn: (iid: string) => erpApi(api).setPrimaryImage(detailId!, iid),
    onSuccess: () => { invalidate(); toast.ok("已设为主图"); },
    onError: (e) => err(e, "操作失败"),
  });
  const reorder = useMutation({
    mutationFn: (ids: string[]) => erpApi(api).reorderImages(detailId!, ids),
    onSuccess: () => { invalidate(); toast.ok("排序已保存"); },
    onError: (e) => err(e, "排序失败"),
  });

  async function onDropAt(targetIdx: number) {
    if (dragIdx === null || dragIdx === targetIdx) return;
    const next = [...gallery];
    const [moved] = next.splice(dragIdx, 1);
    next.splice(targetIdx, 0, moved);
    setDragIdx(null);
    reorder.mutate(next.map((g) => g.id));
  }

  const openDetail = (p: ErpProduct) => {
    setDetailId(p.id);
    setEditMode(false);
    setEditForm({ name: p.name, price_cents: String(p.price_cents), currency: p.currency, category_id: p.category_id, stock: String(p.stock), safety_stock: String(p.safety_stock), weight_g: "0", description: "" });
    setVarForm(emptyVar);
    setEditingVar(null);
  };
  const dims = (detail?.product.option_names ?? []) as string[];
  const items = data?.items ?? [];
  const gallery = detail?.images ?? [];

  return (
    <div className="space-y-4">
      <PageHeader title="产品管理" desc="商品主档 · SKU 规格 · 商品图册 · ERP 采购属性"
        actions={<Button onClick={() => setNewOpen(true)}>＋ 新建商品</Button>} />

      <Card bodyClass="p-4">
        <div className="flex flex-wrap items-center gap-3">
          <input value={keyword} onChange={(e) => { setKeyword(e.target.value); setPage(1); }}
            className={`${inputCls} max-w-xs`} placeholder="搜索商品名…" />
          <label className="flex items-center gap-1.5 text-sm text-dim">
            <input type="checkbox" checked={lowStock} onChange={(e) => { setLowStock(e.target.checked); setPage(1); }} />
            仅看低库存
          </label>
          <span className="ml-auto text-xs text-dim">共 {data?.total ?? 0} 件</span>
        </div>
      </Card>

      <Table<ErpProduct>
        rowKey={(p) => p.id}
        cols={[
          { key: "name", label: "商品", render: (p) => (
            <div className="flex items-center gap-2">
              {p.image_url
                ? <img src={p.image_url} alt="" className="h-8 w-8 rounded object-cover" />
                : <span className="flex h-8 w-8 items-center justify-center rounded bg-surface text-dim">📦</span>}
              <span className="font-medium">{p.name}</span>
            </div>) },
          { key: "price", label: "售价", render: (p) => fmtMoney(p.price_cents, p.currency) },
          { key: "stock", label: "库存", render: (p) => <span className={p.stock <= p.safety_stock ? "font-semibold text-err" : ""}>{p.stock}</span> },
          { key: "safety", label: "安全库存", render: (p) => p.safety_stock },
          { key: "purchase", label: "采购价", render: (p) => p.purchase_price_cents ? fmtMoney(p.purchase_price_cents) : "—" },
          { key: "barcode", label: "条码", render: (p) => p.barcode || "—" },
          { key: "active", label: "状态", render: (p) => <Badge tone={p.active ? "accent" : "neutral"}>{p.active ? "在售" : "下架"}</Badge> },
          { key: "op", label: "操作", render: (p) => <Button variant="ghost" onClick={() => openDetail(p)}>管理</Button> },
        ]}
        rows={items}
        loading={isLoading}
        error={isError ? "商品列表加载失败" : null}
        onRetry={() => refetch()}
        empty="暂无商品，点击右上角新建"
      />

      {/* 分页 */}
      {(data?.total ?? 0) > pageSize && (
        <div className="flex items-center justify-between">
          <span className="text-xs text-dim">共 {data?.total ?? 0} 件 · 第 {page} 页</span>
          <div className="flex gap-2">
            <Button variant="ghost" disabled={page <= 1} onClick={() => setPage((p) => p - 1)}>上一页</Button>
            <Button variant="ghost" disabled={(data?.total ?? 0) <= page * pageSize}
              onClick={() => setPage((p) => p + 1)}>下一页</Button>
          </div>
        </div>
      )}

      {/* 新建商品弹窗 */}
      <Modal open={newOpen} onClose={() => setNewOpen(false)} title="新建商品" width="max-w-xl">
        <div className="grid grid-cols-2 gap-x-3">
          <Field label="商品名 *" className="col-span-2"><input className={inputCls} value={newForm.name}
            onChange={(e) => setNewForm({ ...newForm, name: e.target.value })} placeholder="如 304 不锈钢 M6 螺丝" /></Field>
          <Field label="售价（分）*"><input type="number" className={inputCls} value={newForm.price_cents}
            onChange={(e) => setNewForm({ ...newForm, price_cents: e.target.value })} /></Field>
          <Field label="币种"><select className={selectCls} value={newForm.currency}
            onChange={(e) => setNewForm({ ...newForm, currency: e.target.value })}>
            {["USD", "EUR", "JPY", "GBP", "HKD", "CNY"].map((c) => <option key={c}>{c}</option>)}
          </select></Field>
          <Field label="分类"><select className={selectCls} value={newForm.category_id}
            onChange={(e) => setNewForm({ ...newForm, category_id: e.target.value })}>
            <option value="">未分类</option>
            {(cats?.categories ?? []).map((c: CategoryRow) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select></Field>
          <Field label="规格维度（逗号分隔）"><input className={inputCls} value={newForm.option_names}
            onChange={(e) => setNewForm({ ...newForm, option_names: e.target.value })} placeholder="如 Color, Size" /></Field>
          <Field label="库存"><input type="number" className={inputCls} value={newForm.stock}
            onChange={(e) => setNewForm({ ...newForm, stock: e.target.value })} /></Field>
          <Field label="安全库存"><input type="number" className={inputCls} value={newForm.safety_stock}
            onChange={(e) => setNewForm({ ...newForm, safety_stock: e.target.value })} /></Field>
          <Field label="采购价（分）"><input type="number" className={inputCls} value={newForm.purchase_price_cents}
            onChange={(e) => setNewForm({ ...newForm, purchase_price_cents: e.target.value })} /></Field>
          <Field label="条码"><input className={inputCls} value={newForm.barcode}
            onChange={(e) => setNewForm({ ...newForm, barcode: e.target.value })} /></Field>
          <Field label="商品描述" className="col-span-2"><textarea rows={2} className={inputCls} value={newForm.description}
            onChange={(e) => setNewForm({ ...newForm, description: e.target.value })} /></Field>
        </div>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="ghost" onClick={() => setNewOpen(false)}>取消</Button>
          <Button onClick={() => create.mutate()} disabled={!newForm.name.trim()}>创建</Button>
        </div>
      </Modal>

      {/* 商品详情弹窗：基本信息 + 图册 + SKU */}
      <Modal open={!!detailId} onClose={() => setDetailId(null)}
        title={`商品管理 · ${detail?.product.name ?? ""}`} width="max-w-2xl">
        {detailLoading || !detail ? null : (
          <div className="space-y-5">
            {/* 基本信息（只读摘要 / 编辑表单） */}
            <div>
              <div className="mb-2 flex items-center justify-between">
                <h3 className="text-sm font-semibold">基本信息</h3>
                {!editMode
                  ? <Button variant="ghost" onClick={() => setEditMode(true)}>编辑</Button>
                  : <div className="flex gap-2">
                      <Button variant="ghost" onClick={() => setEditMode(false)}>取消</Button>
                      <Button onClick={() => saveProduct.mutate()}>保存</Button>
                    </div>}
              </div>
              {editMode ? (
                <div className="grid grid-cols-2 gap-x-3">
                  <Field label="商品名 *" className="col-span-2"><input className={inputCls} value={editForm.name}
                    onChange={(e) => setEditForm({ ...editForm, name: e.target.value })} /></Field>
                  <Field label="售价（分）"><input type="number" className={inputCls} value={editForm.price_cents}
                    onChange={(e) => setEditForm({ ...editForm, price_cents: e.target.value })} /></Field>
                  <Field label="币种"><select className={selectCls} value={editForm.currency}
                    onChange={(e) => setEditForm({ ...editForm, currency: e.target.value })}>
                    {["USD", "EUR", "JPY", "GBP", "HKD", "CNY"].map((c) => <option key={c}>{c}</option>)}
                  </select></Field>
                  <Field label="分类"><select className={selectCls} value={editForm.category_id}
                    onChange={(e) => setEditForm({ ...editForm, category_id: e.target.value })}>
                    <option value="">未分类</option>
                    {(cats?.categories ?? []).map((c: CategoryRow) => <option key={c.id} value={c.id}>{c.name}</option>)}
                  </select></Field>
                  <Field label="库存"><input type="number" className={inputCls} value={editForm.stock}
                    onChange={(e) => setEditForm({ ...editForm, stock: e.target.value })} /></Field>
                  <Field label="安全库存"><input type="number" className={inputCls} value={editForm.safety_stock}
                    onChange={(e) => setEditForm({ ...editForm, safety_stock: e.target.value })} /></Field>
                  <Field label="重量(g)"><input type="number" className={inputCls} value={editForm.weight_g}
                    onChange={(e) => setEditForm({ ...editForm, weight_g: e.target.value })} /></Field>
                  <Field label="描述" className="col-span-2"><textarea rows={2} className={inputCls} value={editForm.description}
                    onChange={(e) => setEditForm({ ...editForm, description: e.target.value })} /></Field>
                </div>
              ) : (
                <div className="grid grid-cols-2 gap-x-3 text-sm">
                  <Field label="售价"><span className="font-medium">{fmtMoney(detail.product.price_cents as number, String(detail.product.currency ?? "USD"))}</span></Field>
                  <Field label="库存 / 安全"><span className="font-medium">{detail.product.stock as number} / {detail.product.safety_stock as number}</span></Field>
                  <Field label="采购价"><span className="font-medium">{fmtMoney(detail.product.purchase_price_cents as number)}</span></Field>
                  <Field label="条码"><span className="font-medium">{String(detail.product.barcode ?? "—")}</span></Field>
                  <Field label="规格维度" className="col-span-2"><span className="font-medium">{(detail.product.option_names ?? []).join(" / ") || "无规格"}</span></Field>
                </div>
              )}
            </div>

            {/* 商品图册 */}
            <div>
              <div className="mb-2 flex items-center justify-between">
                <h3 className="text-sm font-semibold">商品图册（{gallery.length}）</h3>
                <label className={`cursor-pointer rounded-md border border-border bg-surface px-3 py-1.5 text-xs text-dim hover:text-text ${uploading ? "opacity-50" : ""}`}>
                  {uploading ? "上传中…" : "＋ 上传图片（可多选）"}
                  <input ref={galleryRef} type="file" multiple accept="image/png,image/jpeg,image/webp,image/gif" className="hidden"
                    onChange={(e) => onGalleryFiles(e.target.files)} />
                </label>
              </div>
              {gallery.length === 0 ? (
                <div className="flex h-24 items-center justify-center rounded-lg border border-dashed border-border text-sm text-dim">
                  暂无图片，点击右上角上传
                </div>
              ) : (
                <div className="flex gap-2 overflow-x-auto pb-1">
                  {gallery.map((img, i) => (
                    <div key={img.id}
                      draggable
                      onDragStart={() => setDragIdx(i)}
                      onDragOver={(e) => e.preventDefault()}
                      onDrop={() => onDropAt(i)}
                      className={`group relative shrink-0 cursor-grab rounded-lg ${dragIdx === i ? "opacity-40" : ""}`}
                      title="拖拽排序">
                      <img src={img.url} alt="" className="h-20 w-20 rounded-lg border border-border object-cover" />
                      {img.is_primary && <span className="absolute left-1 top-1 rounded bg-accent px-1 text-[10px] text-white">主图</span>}
                      <div className="absolute inset-0 hidden flex-col items-center justify-center gap-1 rounded-lg bg-black/60 group-hover:flex">
                        {!img.is_primary && (
                          <button onClick={() => setPrimary.mutate(img.id)}
                            className="rounded bg-white/90 px-2 py-0.5 text-[11px] text-black">设为主图</button>
                        )}
                        <button onClick={() => delImage.mutate(img.id)}
                          className="rounded bg-err/90 px-2 py-0.5 text-[11px] text-white">删除</button>
                      </div>
                    </div>
                  ))}
                </div>
              )}
            </div>

            {/* SKU 管理 */}
            <div>
              <div className="mb-2 flex items-center justify-between">
                <h3 className="text-sm font-semibold">SKU 规格（{detail.variants.length}）</h3>
                <Button variant="ghost" onClick={() => { setEditingVar(null); setVarForm({ ...emptyVar, options: Object.fromEntries(dims.map((d) => [d, ""])) }); }}>
                  ＋ 添加规格
                </Button>
              </div>
              <div className="max-h-56 overflow-y-auto rounded-lg border border-border">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="border-b border-border text-left text-xs text-dim">
                      <th className="px-3 py-2">SKU</th><th className="px-3 py-2">规格</th>
                      <th className="px-3 py-2">价格</th><th className="px-3 py-2">库存</th><th className="px-3 py-2">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {detail.variants.map((v) => (
                      <tr key={v.id} className="border-b border-border last:border-0">
                        <td className="px-3 py-2 font-medium">{v.sku}</td>
                        <td className="px-3 py-2 text-dim">{Object.entries(v.options).map(([k, val]) => `${k}:${val}`).join(" · ") || "—"}</td>
                        <td className="px-3 py-2">{v.price_cents ? fmtMoney(v.price_cents) : "随主档"}</td>
                        <td className="px-3 py-2">{v.stock}</td>
                        <td className="px-3 py-2">
                          <Button variant="ghost" onClick={() => { setEditingVar(v); setVarForm({ sku: v.sku, options: { ...v.options }, price_cents: String(v.price_cents), stock: String(v.stock), safety_stock: String(v.safety_stock), weight_g: String(v.weight_g), image_url: v.image_url }); }}>编辑</Button>
                          <Button variant="ghost" onClick={() => delVariant.mutate(v.id)}>删除</Button>
                        </td>
                      </tr>
                    ))}
                    {detail.variants.length === 0 && (
                      <tr><td colSpan={5} className="px-3 py-6 text-center text-sm text-dim">暂无规格{dims.length > 0 ? `，按维度 ${dims.join(" / ")} 添加 SKU` : ""}</td></tr>
                    )}
                  </tbody>
                </table>
              </div>

              {(editingVar || varForm.sku || dims.length > 0) && (
                <div className="mt-3 rounded-lg border border-border bg-surface p-3">
                  <p className="mb-2 text-xs font-semibold text-dim">{editingVar ? "编辑规格" : "添加规格"}</p>
                  <div className="grid grid-cols-2 gap-x-3 gap-y-2 sm:grid-cols-4">
                    <Field label="SKU *"><input className={inputCls} value={varForm.sku}
                      onChange={(e) => setVarForm({ ...varForm, sku: e.target.value })} /></Field>
                    {dims.map((d) => (
                      <Field key={d} label={d}><input className={inputCls} value={varForm.options[d] ?? ""}
                        onChange={(e) => setVarForm({ ...varForm, options: { ...varForm.options, [d]: e.target.value } })} /></Field>
                    ))}
                    <Field label="价格（0=随主档）"><input type="number" className={inputCls} value={varForm.price_cents}
                      onChange={(e) => setVarForm({ ...varForm, price_cents: e.target.value })} /></Field>
                    <Field label="库存"><input type="number" className={inputCls} value={varForm.stock}
                      onChange={(e) => setVarForm({ ...varForm, stock: e.target.value })} /></Field>
                    <Field label="重量(g)"><input type="number" className={inputCls} value={varForm.weight_g}
                      onChange={(e) => setVarForm({ ...varForm, weight_g: e.target.value })} /></Field>
                    {editingVar && (
                      <div className="col-span-2 flex items-center gap-2">
                        {varForm.image_url && <img src={varForm.image_url} alt="" className="h-10 w-10 rounded border border-border object-cover" />}
                        <label className="cursor-pointer rounded-md border border-border bg-panel px-3 py-1.5 text-xs text-dim hover:text-text">
                          上传规格图
                          <input ref={varImgRef} type="file" accept="image/png,image/jpeg,image/webp,image/gif" className="hidden"
                            onChange={(e) => onVariantImage(e.target.files?.[0])} />
                        </label>
                      </div>
                    )}
                  </div>
                  <div className="mt-3 flex justify-end gap-2">
                    <Button variant="ghost" onClick={() => { setVarForm(emptyVar); setEditingVar(null); }}>取消</Button>
                    <Button disabled={!varForm.sku.trim()} onClick={() => saveVariant.mutate({ ...varForm, price_cents: Number(varForm.price_cents), stock: Number(varForm.stock), safety_stock: Number(varForm.safety_stock), weight_g: Number(varForm.weight_g) })}>
                      保存规格
                    </Button>
                  </div>
                </div>
              )}
            </div>
          </div>
        )}
      </Modal>
    </div>
  );
}
