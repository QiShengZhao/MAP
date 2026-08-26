import { useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, useAuth } from "@map/shared";
import { erpApi, type CategoryRow, type ErpProduct, type ErpVariant } from "../api";
import { Badge, Card, Field, Modal, PageHeader, Table, fmtMoney, inputCls, selectCls, statusTone, useToast } from "../components/ui";

interface NewProduct { name: string; price_cents: string; currency: string; category_id: string; option_names: string; stock: string; safety_stock: string; purchase_price_cents: string; barcode: string; description: string; image_url: string; names: Record<string, string>; descriptions: Record<string, string>; active: boolean }
interface VarForm { sku: string; options: Record<string, string>; price_cents: string; stock: string; safety_stock: string; weight_g: string; image_url: string; active: boolean }
const emptyNew: NewProduct = { name: "", price_cents: "0", currency: "USD", category_id: "", option_names: "", stock: "0", safety_stock: "5", purchase_price_cents: "0", barcode: "", description: "", image_url: "", names: {}, descriptions: {}, active: true };
const emptyVar: VarForm = { sku: "", options: {}, price_cents: "0", stock: "0", safety_stock: "5", weight_g: "0", image_url: "", active: true };

const listingLabel = (s: string) => ({ published: "已分发", draft: "分发草稿", error: "分发错误", not_listed: "未分发渠道" }[s] ?? s);
const listingTone = (s: string): "accent" | "err" | "warn" | "neutral" => s === "not_listed" ? "neutral" : statusTone(s);
const replTone = (r: string) => r === "high" ? "err" : r === "mid" ? "warn" : "neutral";
const replLabel = (r: string) => r === "high" ? "高" : r === "mid" ? "中" : "低";
const LANGS: Array<[string, string]> = [
  ["en", "English"], ["zh-CN", "简体中文"], ["zh-TW", "繁體中文"],
  ["ja", "日本語"], ["ko", "한국어"], ["de", "Deutsch"], ["fr", "Français"],
  ["es", "Español"], ["pt", "Português"], ["it", "Italiano"],
  ["nl", "Nederlands"], ["ru", "Русский"], ["pl", "Polski"],
  ["sv", "Svenska"], ["tr", "Türkçe"], ["ar", "العربية"], ["th", "ไทย"],
  ["vi", "Tiếng Việt"], ["id", "Bahasa Indonesia"], ["hi", "हिन्दी"],
  ["ms", "Bahasa Melayu"], ["he", "עברית"],
];

interface MatrixDimension { name: string; values: string[] }

function parseMatrixDimensions(raw: string): MatrixDimension[] {
  return raw.split(/\n+/).map((line) => {
    const [name, values = ""] = line.split(/[=：:]/, 2);
    return {
      name: name.trim(),
      values: values.split(/[,，]/).map((value) => value.trim()).filter(Boolean),
    };
  }).filter((dimension) => dimension.name && dimension.values.length > 0);
}

function matrixCombinations(dimensions: MatrixDimension[]): Array<Record<string, string>> {
  if (dimensions.length === 0) return [];
  return dimensions.reduce<Array<Record<string, string>>>(
    (rows, dimension) => rows.flatMap((row) =>
      dimension.values.map((value) => ({ ...row, [dimension.name]: value }))),
    [{}],
  );
}

export function ProductsPage() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [keyword, setKeyword] = useState("");
  const [categoryId, setCategoryId] = useState("");
  const [status, setStatus] = useState<"all" | "active" | "inactive">("all");
  const [supplierId, setSupplierId] = useState("");
  const [lowStock, setLowStock] = useState(false);
  const [page, setPage] = useState(1);
  const pageSize = 20;
  const [selected, setSelected] = useState<string[]>([]);
  const [detailId, setDetailId] = useState<string | null>(null);
  const [editMode, setEditMode] = useState(false);
  const [editForm, setEditForm] = useState({ name: "", price_cents: "0", currency: "USD", category_id: "", safety_stock: "5", weight_g: "0", description: "", names: {} as Record<string, string>, descriptions: {} as Record<string, string> });
  const [newOpen, setNewOpen] = useState(false);
  const [newForm, setNewForm] = useState<NewProduct>(emptyNew);
  const [varForm, setVarForm] = useState<VarForm>(emptyVar);
  const [editingVar, setEditingVar] = useState<ErpVariant | null>(null);
  const [showVarForm, setShowVarForm] = useState(false);
  const [matrixOpen, setMatrixOpen] = useState(false);
  const [matrixLines, setMatrixLines] = useState("颜色=黑色,白色\n尺寸=S,M,L");
  const [matrixPrefix, setMatrixPrefix] = useState("");
  const [matrixPrice, setMatrixPrice] = useState("0");
  const [matrixStock, setMatrixStock] = useState("0");
  const [uploading, setUploading] = useState(false);
  const [dragIdx, setDragIdx] = useState<number | null>(null);
  const [adjustOpen, setAdjustOpen] = useState(false);
  const [adjustForm, setAdjustForm] = useState<{ qty: string; type: "in" | "out" | "adjust"; reason: string }>({ qty: "1", type: "in", reason: "" });
  const [batchOpen, setBatchOpen] = useState(false);
  const [batchKind, setBatchKind] = useState<"category" | "price" | null>(null);
  const [batchCat, setBatchCat] = useState("");
  const [batchPrice, setBatchPrice] = useState("0");
  const [batchCurrency, setBatchCurrency] = useState("USD");
  const galleryRef = useRef<HTMLInputElement>(null);
  const varImgRef = useRef<HTMLInputElement>(null);
  const importRef = useRef<HTMLInputElement>(null);

  const qk = ["erp", "products", keyword, categoryId, status, supplierId, lowStock, page];
  const { data, isLoading, isError, isFetching, dataUpdatedAt, refetch } = useQuery({ queryKey: qk, queryFn: () => erpApi(api).products({
    keyword: keyword || undefined,
    category_id: categoryId || undefined,
    supplier_id: supplierId || undefined,
    active: status === "all" ? undefined : status === "active",
    low_stock_only: lowStock,
    page, page_size: pageSize,
  }), refetchInterval: 10_000, refetchIntervalInBackground: false });
  const { data: cats } = useQuery({ queryKey: ["erp", "categories"], queryFn: () => erpApi(api).categories() });
  const { data: sups } = useQuery({ queryKey: ["erp", "suppliers"], queryFn: () => erpApi(api).suppliers({ page_size: 200 }) });
  const { data: detail, isLoading: detailLoading } = useQuery({
    queryKey: ["erp", "product", detailId],
    queryFn: () => erpApi(api).product(detailId!),
    enabled: !!detailId,
  });

  const invalidate = () => qc.invalidateQueries({ queryKey: ["erp"] });
  const err = (e: unknown, fb: string) => toast.err(e instanceof ApiClientError ? e.message : fb);
  const selSet = new Set(selected);
  const toggle = (id: string) => setSelected((s) => s.includes(id) ? s.filter((x) => x !== id) : [...s, id]);
  const toggleAll = () => setSelected(selSet.size === items.length && items.length > 0 ? [] : items.map((p) => p.id));
  const clearSel = () => setSelected([]);
  const items = data?.items ?? [];
  const pageSkuCount = items.reduce((total, product) => total + product.variant_count, 0);
  const pageActiveSkuCount = items.reduce((total, product) => total + product.active_variant_count, 0);
  const storefrontReadyCount = items.filter((product) => product.storefront_ready).length;
  const pageLowStockCount = items.filter((product) => product.stock <= product.safety_stock).length;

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
      image_url: newForm.image_url,
      names: Object.fromEntries(Object.entries(newForm.names).filter(([, v]) => v.trim())),
      descriptions: Object.fromEntries(Object.entries(newForm.descriptions).filter(([, v]) => v.trim())),
      active: newForm.active,
    }),
    onSuccess: (r) => { invalidate(); toast.ok(`商品已创建 ${r.id.slice(0, 8)}…`); setNewOpen(false); setNewForm(emptyNew); },
    onError: (e) => err(e, "创建失败"),
  });
  const saveVariant = useMutation({
    mutationFn: (b: Record<string, unknown>) => editingVar
      ? erpApi(api).updateVariant(detailId!, editingVar.id, b)
      : erpApi(api).createVariant(detailId!, b),
    onSuccess: () => { invalidate(); toast.ok(editingVar ? "规格已更新" : "规格已添加"); setVarForm(emptyVar); setEditingVar(null); setShowVarForm(false); },
    onError: (e) => err(e, "规格保存失败"),
  });
  const createMatrix = useMutation({
    mutationFn: async () => {
      if (!detailId) throw new Error("请先选择 SPU");
      const dimensions = parseMatrixDimensions(matrixLines);
      const combinations = matrixCombinations(dimensions);
      const prefix = matrixPrefix.trim().replace(/\s+/g, "-").toUpperCase();
      if (!prefix) throw new Error("请填写 SKU 前缀");
      if (dimensions.length === 0) throw new Error("至少填写一个有效规格维度");
      if (combinations.length > 100) throw new Error("一次最多生成 100 个 SKU");
      const existing = new Set((detail?.variants ?? []).map((variant) => variant.sku));
      const rows = combinations.map((options, index) => ({
        sku: `${prefix}-${String(index + 1).padStart(3, "0")}`,
        options,
      }));
      if (rows.some((row) => existing.has(row.sku))) throw new Error("SKU 前缀与现有 SKU 冲突");
      await erpApi(api).updateProduct(detailId, { option_names: dimensions.map((d) => d.name) });
      for (const row of rows) {
        await erpApi(api).createVariant(detailId, {
          ...row,
          price_cents: Number(matrixPrice), stock: Number(matrixStock),
          safety_stock: 5, weight_g: 0, image_url: "", active: true,
        });
      }
      return rows.length;
    },
    onSuccess: (count) => {
      invalidate();
      toast.ok(`已生成 ${count} 个 SKU`);
      setMatrixOpen(false);
    },
    onError: (e) => err(e, e instanceof Error ? e.message : "SKU 矩阵生成失败"),
  });
  const saveProduct = useMutation({
    mutationFn: () => erpApi(api).updateProduct(detailId!, {
      name: editForm.name, price_cents: Number(editForm.price_cents),
      currency: editForm.currency, category_id: editForm.category_id,
      safety_stock: Number(editForm.safety_stock),
      weight_g: Number(editForm.weight_g), description: editForm.description,
      names: Object.fromEntries(Object.entries(editForm.names).filter(([, v]) => v.trim())),
      descriptions: Object.fromEntries(Object.entries(editForm.descriptions).filter(([, v]) => v.trim())),
    }),
    onSuccess: () => { invalidate(); toast.ok("商品信息已更新"); setEditMode(false); },
    onError: (e) => err(e, "保存失败"),
  });
  const adjustStock = useMutation({
    mutationFn: () => erpApi(api).movement({
      product_id: detailId!, qty: Number(adjustForm.qty),
      type: adjustForm.type, reason: adjustForm.reason,
    }),
    onSuccess: () => {
      invalidate();
      toast.ok("库存已调整");
      setAdjustOpen(false);
      setAdjustForm({ qty: "1", type: "in", reason: "" });
    },
    onError: (e) => err(e, "调整失败"),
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
  const batch = useMutation({
    mutationFn: (b: { action: "activate" | "deactivate" | "delete" | "set_category" | "set_price"; ids: string[]; category_id?: string; price_cents?: number; currency?: string }) =>
      erpApi(api).batchProducts(b),
    onSuccess: (r) => { invalidate(); clearSel(); toast.ok(`已处理 ${r.updated} 件`); setBatchOpen(false); setBatchKind(null); },
    onError: (e) => err(e, "批量操作失败"),
  });

  async function onDropAt(targetIdx: number) {
    if (dragIdx === null || dragIdx === targetIdx) return;
    if (gallery.some((image) => image.source === "catalog")) return;
    const next = [...gallery];
    const [moved] = next.splice(dragIdx, 1);
    next.splice(targetIdx, 0, moved);
    setDragIdx(null);
    reorder.mutate(next.map((g) => g.id));
  }

  async function exportCsv() {
    const params = new URLSearchParams();
    if (keyword) params.set("keyword", keyword);
    if (categoryId) params.set("category_id", categoryId);
    if (supplierId) params.set("supplier_id", supplierId);
    if (status !== "all") params.set("active", status === "active" ? "true" : "false");
    if (lowStock) params.set("low_stock_only", "true");
    const token = api.accessToken();
    try {
      const res = await fetch(api.url(`/v1/erp/products/export?${params.toString()}`), {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      });
      if (!res.ok) { toast.err("导出失败"); return; }
      const blob = await res.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url; a.download = "products_export.csv"; a.click();
      URL.revokeObjectURL(url);
      toast.ok("已导出 CSV");
    } catch { toast.err("导出失败"); }
  }

  async function importCsv(file: File) {
    const fd = new FormData();
    fd.append("file", file);
    const token = api.accessToken();
    try {
      const res = await fetch(api.url("/v1/erp/products/import"), {
        method: "POST",
        headers: token ? { Authorization: `Bearer ${token}` } : {},
        body: fd,
      });
      const j = await res.json().catch(() => ({}) as Record<string, number>);
      if (!res.ok) { toast.err((j as Record<string, string>).detail ?? "导入失败"); return; }
      invalidate();
      toast.ok(`导入完成：新建 ${j.created ?? 0}，更新 ${j.updated ?? 0}，跳过 ${j.skipped ?? 0}`);
    } catch { toast.err("导入失败"); }
  }

  const openDetail = (p: ErpProduct) => {
    setDetailId(p.id);
    setEditMode(false);
    setEditForm({ name: p.name, price_cents: String(p.price_cents), currency: p.currency, category_id: p.category_id, safety_stock: String(p.safety_stock), weight_g: String(p.weight_g ?? 0), description: p.description ?? "", names: {}, descriptions: {} });
    setVarForm(emptyVar);
    setEditingVar(null);
  };
  const dims = (detail?.product.option_names ?? []) as string[];
  const gallery = detail?.images ?? [];

  const submitBatchValue = () => {
    if (batchKind === "category") batch.mutate({ action: "set_category", ids: selected, category_id: batchCat });
    else batch.mutate({ action: "set_price", ids: selected, price_cents: Number(batchPrice), currency: batchCurrency });
  };

  return (
    <div className="space-y-4">
      <PageHeader title="SPU / SKU 商品中心" desc="一个 SPU 管商品信息，多个 SKU 管规格、价格、库存与商城销售状态"
        actions={<div className="flex flex-wrap items-center justify-end gap-2">
          <span className="text-xs text-dim">自动同步 · 10 秒{dataUpdatedAt ? ` · ${new Date(dataUpdatedAt).toLocaleTimeString()}` : ""}</span>
          <Button variant="ghost" disabled={isFetching} onClick={() => refetch()}>{isFetching ? "同步中…" : "立即同步"}</Button>
          <Button onClick={() => setNewOpen(true)}>＋ 新建 SPU</Button>
        </div>} />

      <div className="grid gap-3 sm:grid-cols-2 xl:grid-cols-4">
        <Card bodyClass="p-4">
          <p className="text-xs text-dim">SPU 商品总数</p>
          <p className="mt-1 text-2xl font-semibold">{data?.total ?? 0}</p>
          <p className="mt-1 text-xs text-dim">当前筛选下的商品主档</p>
        </Card>
        <Card bodyClass="p-4">
          <p className="text-xs text-dim">本页 SKU</p>
          <p className="mt-1 text-2xl font-semibold">{pageSkuCount}</p>
          <p className="mt-1 text-xs text-dim">其中 {pageActiveSkuCount} 个在商城启用</p>
        </Card>
        <Card bodyClass="p-4">
          <p className="text-xs text-dim">商城就绪 SPU</p>
          <p className="mt-1 text-2xl font-semibold text-accent">{storefrontReadyCount}</p>
          <p className="mt-1 text-xs text-dim">已满足标题、分类、价格和 SKU 状态</p>
        </Card>
        <Card bodyClass="p-4">
          <p className="text-xs text-dim">低库存 SPU</p>
          <p className={`mt-1 text-2xl font-semibold ${pageLowStockCount ? "text-err" : ""}`}>{pageLowStockCount}</p>
          <p className="mt-1 text-xs text-dim">库存已触及安全库存线</p>
        </Card>
      </div>

      <Card bodyClass="p-4">
        <div className="flex flex-wrap items-center gap-3">
          <input value={keyword} onChange={(e) => { setKeyword(e.target.value); setPage(1); }}
            className={`${inputCls} max-w-xs`} placeholder="搜索商品名…" />
          <select className={selectCls} value={categoryId} onChange={(e) => { setCategoryId(e.target.value); setPage(1); }}>
            <option value="">全部分类</option>
            {(cats?.categories ?? []).map((c: CategoryRow) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select>
          <select className={selectCls} value={status} onChange={(e) => { setStatus(e.target.value as typeof status); setPage(1); }}>
            <option value="all">全部状态</option>
            <option value="active">在售</option>
            <option value="inactive">下架</option>
          </select>
          <select className={selectCls} value={supplierId} onChange={(e) => { setSupplierId(e.target.value); setPage(1); }}>
            <option value="">全部供应商</option>
            {(sups?.suppliers ?? []).map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
          </select>
          <label className="flex items-center gap-1.5 text-sm text-dim">
            <input type="checkbox" checked={lowStock} onChange={(e) => { setLowStock(e.target.checked); setPage(1); }} />
            仅看低库存
          </label>
          <span className="ml-auto flex items-center gap-2">
            <Button variant="ghost" onClick={exportCsv}>导出 CSV</Button>
            <Button variant="ghost" onClick={() => importRef.current?.click()}>导入 CSV</Button>
            <input ref={importRef} type="file" accept=".csv,text/csv" className="hidden"
              onChange={(e) => { const f = e.target.files?.[0]; if (f) importCsv(f); if (importRef.current) importRef.current.value = ""; }} />
          </span>
          <span className="text-xs text-dim">共 {data?.total ?? 0} 件</span>
        </div>
      </Card>

      {selected.length > 0 && (
        <Card bodyClass="p-3">
          <div className="flex flex-wrap items-center gap-2">
            <span className="text-sm font-medium">已选 {selected.length} 件</span>
            <Button variant="ghost" onClick={() => batch.mutate({ action: "activate", ids: selected })}>批量上架</Button>
            <Button variant="ghost" onClick={() => batch.mutate({ action: "deactivate", ids: selected })}>批量下架</Button>
            <Button variant="ghost" onClick={() => { setBatchKind("category"); setBatchCat(""); setBatchOpen(true); }}>批量改分类</Button>
            <Button variant="ghost" onClick={() => { setBatchKind("price"); setBatchPrice("0"); setBatchCurrency("USD"); setBatchOpen(true); }}>批量改价</Button>
            <Button variant="danger" onClick={() => { if (window.confirm(`确认删除 ${selected.length} 件商品？此操作不可恢复。`)) batch.mutate({ action: "delete", ids: selected }); }}>批量删除</Button>
            <Button variant="ghost" onClick={clearSel}>取消选择</Button>
          </div>
        </Card>
      )}

      <Table<ErpProduct>
        rowKey={(p) => p.id}
        cols={[
          { key: "sel", label: <input type="checkbox" checked={selSet.size === items.length && items.length > 0} onChange={toggleAll} />,
            render: (p) => <input type="checkbox" checked={selSet.has(p.id)} onChange={() => toggle(p.id)} /> },
          { key: "name", label: "SPU 商品", render: (p) => (
            <div className="flex items-center gap-2">
              {p.image_url
                ? <img src={p.image_url} alt="" className="h-8 w-8 rounded object-cover" />
                : <span className="flex h-8 w-8 items-center justify-center rounded bg-surface text-dim">📦</span>}
              <span><span className="block font-medium">{p.name}</span>
                <span className="text-[11px] text-dim">SPU · {p.id.slice(0, 8)}</span></span>
            </div>) },
          { key: "sku", label: "SKU", render: (p) => (
            <div><span className="font-semibold">{p.variant_count}</span>
              <span className="ml-1 text-xs text-dim">个</span>
              <p className="text-[11px] text-dim">可售 {p.active_variant_count} · 库存 {p.variant_stock}</p></div>) },
          { key: "price", label: "售价", render: (p) => fmtMoney(p.price_cents, p.currency) },
          { key: "stock", label: "库存", render: (p) => <span className={p.low_stock ? "font-semibold text-err" : ""}>{p.stock}<small className="ml-1 text-dim">{p.stock_source === "sku" ? "SKU" : "SPU"}</small></span> },
          { key: "safety", label: "安全库存", render: (p) => p.safety_stock },
          { key: "sales", label: "近30日销量", render: (p) => p.sales_30d },
          { key: "transit", label: "在途", render: (p) => p.in_transit > 0 ? <span className="text-accent">{p.in_transit}</span> : "—" },
          { key: "repl", label: "补货紧急度", render: (p) => <Badge tone={replTone(p.replenishment)}>{replLabel(p.replenishment)}</Badge> },
          { key: "listing", label: "渠道分发", render: (p) => <Badge tone={listingTone(p.listing_status)}>{listingLabel(p.listing_status)}</Badge> },
          { key: "storefront", label: "商城同步", render: (p) => <Badge tone={p.storefront_ready ? "accent" : "warn"}>{p.storefront_ready ? "商城可售" : "待完善"}</Badge> },
          { key: "purchase", label: "采购价", render: (p) => p.purchase_price_cents ? fmtMoney(p.purchase_price_cents, p.currency) : "—" },
          { key: "barcode", label: "条码", render: (p) => p.barcode || "—" },
          { key: "active", label: "状态", render: (p) => <Badge tone={p.active ? "accent" : "neutral"}>{p.active ? "在售" : "下架"}</Badge> },
          { key: "op", label: "操作", action: true, render: (p) => <Button variant="ghost" onClick={() => openDetail(p)}>管理 SPU / SKU</Button> },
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
          <Field label="主图 URL" className="col-span-2"><input className={inputCls} value={newForm.image_url}
            onChange={(e) => setNewForm({ ...newForm, image_url: e.target.value })} placeholder="https://…（可选，创建后也可在图册中上传/设置）" /></Field>
          <details className="col-span-2 rounded-lg border border-border px-3 py-2">
            <summary className="cursor-pointer text-xs text-dim">多语言标题/描述（22 语，仅填需要覆盖的）</summary>
            <div className="mt-2 max-h-80 space-y-2 overflow-y-auto">
              {LANGS.map(([code]) => (
                <div key={code} className="grid grid-cols-2 gap-2">
                  <input className={inputCls} placeholder={`标题 (${code})`}
                    value={newForm.names[code] ?? ""}
                    onChange={(e) => setNewForm({ ...newForm, names: { ...newForm.names, [code]: e.target.value } })} />
                  <input className={inputCls} placeholder={`描述 (${code})`}
                    value={newForm.descriptions[code] ?? ""}
                    onChange={(e) => setNewForm({ ...newForm, descriptions: { ...newForm.descriptions, [code]: e.target.value } })} />
                </div>
              ))}
            </div>
          </details>
          <div className="col-span-2 flex items-center gap-3 text-xs text-dim">
            <label className="flex items-center gap-1.5">
              <input type="radio" checked={newForm.active}
                onChange={() => setNewForm({ ...newForm, active: true })} />
              直接上架（需售价 &gt; 0 且有分类）
            </label>
            <label className="flex items-center gap-1.5">
              <input type="radio" checked={!newForm.active}
                onChange={() => setNewForm({ ...newForm, active: false })} />
              保存草稿（不校验上架条件）
            </label>
          </div>
          {newForm.active && (!Number(newForm.price_cents) || !newForm.category_id) && (
            <p className="col-span-2 text-xs text-err">直接上架要求售价大于 0 且已选择分类</p>
          )}
        </div>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="ghost" onClick={() => setNewOpen(false)}>取消</Button>
          <Button onClick={() => create.mutate()} disabled={!newForm.name.trim()}>创建</Button>
        </div>
      </Modal>

      {/* 商品详情弹窗：基本信息 + 图册 + SKU */}
      <Modal open={!!detailId} onClose={() => setDetailId(null)}
        title={`SPU 商品档案 · ${detail?.product.name ?? ""}`} width="max-w-6xl">
        {detailLoading || !detail ? null : (
          <div className="space-y-5">
            {/* 基本信息（只读摘要 / 编辑表单） */}
            <div>
              <div className="mb-2 flex items-center justify-between">
                <h3 className="text-sm font-semibold">基本信息</h3>
                {!editMode
                  ? <div className="flex gap-2">
                      <Button variant="ghost" onClick={() => setAdjustOpen(true)}>调整库存</Button>
                      <Button variant="ghost" onClick={() => { setEditForm((f) => ({ ...f, names: { ...((detail.product.names as Record<string, string>) ?? {}) }, descriptions: { ...((detail.product.descriptions as Record<string, string>) ?? {}) } })); setEditMode(true); }}>编辑</Button>
                    </div>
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
                  <Field label="安全库存"><input type="number" className={inputCls} value={editForm.safety_stock}
                    onChange={(e) => setEditForm({ ...editForm, safety_stock: e.target.value })} /></Field>
                  <Field label="重量(g)"><input type="number" className={inputCls} value={editForm.weight_g}
                    onChange={(e) => setEditForm({ ...editForm, weight_g: e.target.value })} /></Field>
                  <Field label="描述" className="col-span-2"><textarea rows={2} className={inputCls} value={editForm.description}
                    onChange={(e) => setEditForm({ ...editForm, description: e.target.value })} /></Field>
                  <details className="col-span-2 rounded-lg border border-border px-3 py-2">
                    <summary className="cursor-pointer text-xs text-dim">多语言标题/描述（22 语，仅填需要覆盖的）</summary>
                    <div className="mt-2 max-h-80 space-y-2 overflow-y-auto">
                      {LANGS.map(([code]) => (
                        <div key={code} className="grid grid-cols-2 gap-2">
                          <input className={inputCls} placeholder={`标题 (${code})`}
                            value={editForm.names[code] ?? ""}
                            onChange={(e) => setEditForm({ ...editForm, names: { ...editForm.names, [code]: e.target.value } })} />
                          <input className={inputCls} placeholder={`描述 (${code})`}
                            value={editForm.descriptions[code] ?? ""}
                            onChange={(e) => setEditForm({ ...editForm, descriptions: { ...editForm.descriptions, [code]: e.target.value } })} />
                        </div>
                      ))}
                    </div>
                  </details>
                </div>
              ) : (
                <div className="grid grid-cols-2 gap-x-3 text-sm">
                  <Field label="售价"><span className="font-medium">{fmtMoney(detail.product.price_cents as number, String(detail.product.currency ?? "USD"))}</span></Field>
                  <Field label={`${detail.product.stock_source === "sku" ? "SKU" : "SPU"} 库存 / 安全`}><span className="font-medium">{detail.product.stock as number} / {detail.product.safety_stock as number}</span></Field>
                  <Field label="采购价"><span className="font-medium">{fmtMoney(detail.product.purchase_price_cents as number, String(detail.product.currency ?? "USD"))}</span></Field>
                  <Field label="条码"><span className="font-medium">{String(detail.product.barcode ?? "—")}</span></Field>
                  <Field label="重量(g)"><span className="font-medium">{detail.product.weight_g as number}</span></Field>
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
                      draggable={img.source !== "catalog"}
                      onDragStart={() => { if (img.source !== "catalog") setDragIdx(i); }}
                      onDragOver={(e) => e.preventDefault()}
                      onDrop={() => onDropAt(i)}
                      className={`group relative shrink-0 rounded-lg ${img.source === "catalog" ? "" : "cursor-grab"} ${dragIdx === i ? "opacity-40" : ""}`}
                      title={img.source === "catalog" ? "商城主图（上传图册后可管理）" : "拖拽排序"}>
                      <img src={img.url} alt="" className="h-20 w-20 rounded-lg border border-border object-cover" />
                      {img.is_primary && <span className="absolute left-1 top-1 rounded bg-accent px-1 text-[10px] text-white">主图</span>}
                      {img.source !== "catalog" && <div className="absolute inset-0 hidden flex-col items-center justify-center gap-1 rounded-lg bg-black/60 group-hover:flex">
                        {!img.is_primary && (
                          <button onClick={() => setPrimary.mutate(img.id)}
                            className="rounded bg-white/90 px-2 py-0.5 text-[11px] text-black">设为主图</button>
                        )}
                        <button onClick={() => delImage.mutate(img.id)}
                          className="rounded bg-err/90 px-2 py-0.5 text-[11px] text-white">删除</button>
                      </div>}
                    </div>
                  ))}
                </div>
              )}
            </div>

            {/* SKU 管理 */}
            <div>
              <div className="mb-2 flex items-center justify-between">
                <div>
                  <h3 className="text-sm font-semibold">SKU 规格矩阵（{detail.variants.length}）</h3>
                  <p className="text-xs text-dim">每个 SKU 独立维护规格、销售价、库存、图片和商城状态</p>
                </div>
                <div className="flex gap-2">
                  <Button variant="ghost" onClick={() => { setMatrixPrefix(String(detail.product.name ?? "SPU").slice(0, 12)); setMatrixLines(dims.length ? dims.map((d) => `${d}=`).join("\n") : "颜色=黑色,白色\n尺寸=S,M,L"); setMatrixOpen((open) => !open); }}>
                    批量生成 SKU
                  </Button>
                  <Button variant="ghost" onClick={() => { setEditingVar(null); setVarForm({ ...emptyVar, options: Object.fromEntries(dims.map((d) => [d, ""])) }); setShowVarForm(true); }}>
                    ＋ 单个 SKU
                  </Button>
                </div>
              </div>
              {matrixOpen && (
                <div className="mb-3 rounded-lg border border-accent/40 bg-surface p-4">
                  <div className="grid gap-3 md:grid-cols-2">
                    <Field label="规格维度与选项">
                      <textarea rows={4} className={inputCls} value={matrixLines}
                        onChange={(e) => setMatrixLines(e.target.value)}
                        placeholder={"颜色=黑色,白色\n尺寸=S,M,L"} />
                    </Field>
                    <div className="grid grid-cols-2 gap-x-3">
                      <Field label="SKU 前缀"><input className={inputCls} value={matrixPrefix}
                        onChange={(e) => setMatrixPrefix(e.target.value)} placeholder="例如 TS2026" /></Field>
                      <Field label="每个 SKU 初始库存"><input type="number" min="0" className={inputCls} value={matrixStock}
                        onChange={(e) => setMatrixStock(e.target.value)} /></Field>
                      <Field label="SKU 售价（分，0=随 SPU）"><input type="number" min="0" className={inputCls} value={matrixPrice}
                        onChange={(e) => setMatrixPrice(e.target.value)} /></Field>
                      <div className="self-end pb-3 text-sm">
                        将生成 <strong>{matrixCombinations(parseMatrixDimensions(matrixLines)).length}</strong> 个 SKU
                      </div>
                    </div>
                  </div>
                  <div className="mt-3 flex justify-end gap-2">
                    <Button variant="ghost" onClick={() => setMatrixOpen(false)}>取消</Button>
                    <Button disabled={createMatrix.isPending} onClick={() => createMatrix.mutate()}>
                      {createMatrix.isPending ? "生成中…" : "生成 SKU 矩阵"}
                    </Button>
                  </div>
                </div>
              )}
              <div className="max-h-56 overflow-y-auto rounded-lg border border-border">
                <table className="w-full text-sm">
                  <thead>
                    <tr className="border-b border-border text-left text-xs text-dim">
                      <th className="px-3 py-2">SKU</th><th className="px-3 py-2">规格</th>
                      <th className="px-3 py-2">价格</th><th className="px-3 py-2">库存</th><th className="px-3 py-2">状态</th><th className="px-3 py-2">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {detail.variants.map((v) => (
                      <tr key={v.id} className="border-b border-border last:border-0">
                        <td className="px-3 py-2 font-medium">{v.sku}</td>
                        <td className="px-3 py-2 text-dim">{Object.entries(v.options).map(([k, val]) => `${k}:${val}`).join(" · ") || "—"}</td>
                        <td className="px-3 py-2">{v.price_cents ? fmtMoney(v.price_cents) : "随主档"}</td>
                        <td className="px-3 py-2">{v.stock}</td>
                        <td className="px-3 py-2"><Badge tone={v.active ? "accent" : "neutral"}>{v.active ? "启用" : "停用"}</Badge></td>
                        <td className="px-3 py-2">
                          <span className="row-actions">
                            <Button variant="ghost" onClick={() => { setEditingVar(v); setVarForm({ sku: v.sku, options: { ...v.options }, price_cents: String(v.price_cents), stock: String(v.stock), safety_stock: String(v.safety_stock), weight_g: String(v.weight_g), image_url: v.image_url, active: v.active }); setShowVarForm(true); }}>编辑</Button>
                            <Button variant="ghost" onClick={() => delVariant.mutate(v.id)}>删除</Button>
                          </span>
                        </td>
                      </tr>
                    ))}
                    {detail.variants.length === 0 && (
                      <tr><td colSpan={6} className="px-3 py-6 text-center text-sm text-dim">暂无规格{dims.length > 0 ? `，按维度 ${dims.join(" / ")} 添加 SKU` : ""}</td></tr>
                    )}
                  </tbody>
                </table>
              </div>

              {(editingVar || showVarForm) && (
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
                    <label className="flex items-center gap-2 self-end pb-2 text-sm">
                      <input type="checkbox" checked={varForm.active}
                        onChange={(e) => setVarForm({ ...varForm, active: e.target.checked })} />
                      在商城启用此 SKU
                    </label>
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
                    <Button variant="ghost" onClick={() => { setVarForm(emptyVar); setEditingVar(null); setShowVarForm(false); }}>取消</Button>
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

      {/* 调整库存弹窗：走原子库存系统，避免直写主档 stock */}
      <Modal open={adjustOpen} onClose={() => setAdjustOpen(false)} title={`调整库存 · ${detail?.product.name ?? ""}`} width="max-w-sm">
        <div className="space-y-3">
          <Field label="类型">
            <select className={selectCls} value={adjustForm.type} onChange={(e) => setAdjustForm({ ...adjustForm, type: e.target.value as "in" | "out" | "adjust" })}>
              <option value="in">入库 (+)</option>
              <option value="out">出库 (-)</option>
              <option value="adjust">盘点调整</option>
            </select>
          </Field>
          <Field label="数量（>0）"><input type="number" className={inputCls} value={adjustForm.qty}
            onChange={(e) => setAdjustForm({ ...adjustForm, qty: e.target.value })} /></Field>
          <Field label="原因"><input className={inputCls} value={adjustForm.reason}
            onChange={(e) => setAdjustForm({ ...adjustForm, reason: e.target.value })} placeholder="如 采购到货 / 盘点校正" /></Field>
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={() => setAdjustOpen(false)}>取消</Button>
            <Button onClick={() => adjustStock.mutate()} disabled={!Number(adjustForm.qty) || Number(adjustForm.qty) <= 0}>确定</Button>
          </div>
        </div>
      </Modal>

      {/* 批量改分类 / 改价弹窗 */}
      <Modal open={batchOpen} onClose={() => setBatchOpen(false)} title={batchKind === "category" ? "批量改分类" : "批量改价"} width="max-w-sm">
        <div className="space-y-3">
          {batchKind === "category" ? (
            <Field label="目标分类">
              <select className={selectCls} value={batchCat} onChange={(e) => setBatchCat(e.target.value)}>
                <option value="">未分类</option>
                {(cats?.categories ?? []).map((c: CategoryRow) => <option key={c.id} value={c.id}>{c.name}</option>)}
              </select>
            </Field>
          ) : (
            <>
              <Field label="新售价（分）"><input type="number" className={inputCls} value={batchPrice}
                onChange={(e) => setBatchPrice(e.target.value)} /></Field>
              <Field label="币种"><select className={selectCls} value={batchCurrency}
                onChange={(e) => setBatchCurrency(e.target.value)}>
                {["USD", "EUR", "JPY", "GBP", "HKD", "CNY"].map((c) => <option key={c}>{c}</option>)}
              </select></Field>
            </>
          )}
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={() => setBatchOpen(false)}>取消</Button>
            <Button onClick={submitBatchValue}
              disabled={batchKind === "category" ? !batchCat : !Number(batchPrice)}>确定</Button>
          </div>
        </div>
      </Modal>
    </div>
  );
}
