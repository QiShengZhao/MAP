import { DimensionEditor, VariantSchemaEditor } from "../components/VariantSchemaEditor";
import { ProductSalePolicy } from "../components/ProductSalePolicy";
import { useInventoryCommand } from "../lib/inventory-command";
import type { Col } from "../components/ui";
import { useEffect, useRef, useState } from "react";
import { useSearchParams } from "react-router-dom";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button } from "@shop/shared";
import { Boxes, Columns3, Download, ImageOff, Layers3, Package, PackageCheck, Plus, RefreshCw, RotateCcw, Search, TriangleAlert, Upload } from "lucide-react";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi, type CategoryRow, type ErpProduct, type ErpVariant } from "../api";
import { Badge, Card, ErrorBox, Field, Loading, Modal, PageHeader, Table, fmtMoney, inputCls, selectCls, statusTone, useToast } from "../components/ui";

interface NewProduct { payment_provider: string; name: string; price_cents: string; currency: string; category_id: string; option_names: string; stock: string; safety_stock: string; purchase_price_cents: string; barcode: string; description: string; image_url: string; hs_code: string; country_of_origin: string; names: Record<string, string>; descriptions: Record<string, string>; active: boolean }
interface VarForm { barcode: string; sku: string; options: Record<string, string>; price_cents: string; stock: string; safety_stock: string; weight_g: string; image_url: string; active: boolean }
interface MatrixDraftRow extends VarForm { rowId: string }
const emptyNew: NewProduct = { payment_provider: "stripe", name: "", price_cents: "0", currency: "USD", category_id: "", option_names: "", stock: "0", safety_stock: "5", purchase_price_cents: "0", barcode: "", description: "", image_url: "", hs_code: "", country_of_origin: "", names: {}, descriptions: {}, active: false };
const emptyVar: VarForm = { barcode: "", sku: "", options: {}, price_cents: "0", stock: "0", safety_stock: "5", weight_g: "0", image_url: "", active: true };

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

const HS_CODE_RE = /^\d{6,10}$/;
const ISO2_RE = /^[A-Z]{2}$/;
const PRODUCT_SECTIONS = [
  { key: "overview", label: "基本信息" },
  { key: "gallery", label: "商品图册" },
  { key: "sku", label: "SKU 规格" },
  { key: "sale", label: "销售与交付" },
] as const;

function tradeFieldErrors(hsCode: string, countryOfOrigin: string): { hs: string; country: string } {
  const hs = hsCode.trim();
  const country = countryOfOrigin.trim().toUpperCase();
  return {
    hs: hs && !HS_CODE_RE.test(hs) ? "HS 编码需为 6-10 位数字（不含空格、字母或分隔符）" : "",
    country: country && !ISO2_RE.test(country) ? "原产国需为 ISO 3166-1 alpha-2 两位大写字母，例如 CN、DE" : "",
  };
}

interface MatrixDimension { name: string; values: string[] }

function parseMatrixDimensions(raw: string): MatrixDimension[] {
  return raw.split(/\n+/).map((line) => {
    const separator = line.search(/[=：:]/);
    const name = separator < 0 ? line : line.slice(0, separator);
    const values = separator < 0 ? "" : line.slice(separator + 1);
    return {
      name: name.trim(),
      values: values.split(/[,，]/).map((value) => value.trim()).filter(Boolean),
    };
  }).filter((dimension) => dimension.name && dimension.values.length > 0);
}

function matrixSize(dimensions: MatrixDimension[]): number {
  return dimensions.length ? dimensions.reduce((count, dimension) => count * dimension.values.length, 1) : 0;
}

function matrixCombinations(dimensions: MatrixDimension[]): Array<Record<string, string>> {
  if (matrixSize(dimensions) > 100) return [];
  if (dimensions.length === 0) return [];
  return dimensions.reduce<Array<Record<string, string>>>(
    (rows, dimension) => rows.flatMap((row) =>
      dimension.values.map((value) => ({ ...row, [dimension.name]: value }))),
    [{}],
  );
}

const SKU_RE = /^[A-Z0-9][A-Z0-9._-]{0,63}$/i;

function matrixSourceErrors(raw: string): string[] {
  const lines = raw.split(/\n+/).map((line) => line.trim()).filter(Boolean);
  if (lines.length === 0) return ["至少填写一个规格维度"];
  const errors: string[] = [];
  if (lines.length > 5) errors.push("最多支持 5 个规格维度");
  if (matrixSize(parseMatrixDimensions(raw)) > 100) errors.push("一次最多生成 100 个 SKU，请减少规格值");
  const names: string[] = [];
  lines.forEach((line, index) => {
    const separator = line.search(/[=：:]/);
    if (separator < 1) {
      errors.push(`第 ${index + 1} 行缺少“=”和规格值`);
      return;
    }
    const name = line.slice(0, separator).trim();
    const values = line.slice(separator + 1).split(/[,，]/).map((value) => value.trim()).filter(Boolean);
    names.push(name.toLocaleLowerCase());
    if (values.length === 0) errors.push(`“${name}”至少需要一个规格值`);
    if (new Set(values.map((value) => value.toLocaleLowerCase())).size !== values.length) {
      errors.push(`“${name}”包含重复规格值`);
    }
  });
  if (new Set(names).size !== names.length) errors.push("规格维度名称不能重复");
  return errors;
}

function variantReadiness(variant: ErpVariant, dimensions: string[], productPrice: number) {
  const blocking: string[] = [];
  const warnings: string[] = [];
  if (!variant.sku.trim() || variant.sku.trim().length > 64) blocking.push("SKU 编码需为 1–64 位");
  dimensions.forEach((name) => {
    if (!String(variant.options[name] ?? "").trim()) blocking.push(`缺少${name}`);
  });
  if (variant.active && !variant.price_cents && productPrice <= 0) blocking.push("缺少有效售价");
  if (!variant.image_url) warnings.push("未配置规格图");
  return { blocking, warnings };
}

function ProductThumbnail({ src }: { src: string }) {
  const [failed, setFailed] = useState(false);
  return (
    <span className="flex h-11 w-11 shrink-0 items-center justify-center overflow-hidden rounded-lg border border-border bg-surface text-dim">
      {!src ? <Package size={19} aria-label="暂无主图" /> : failed
        ? <ImageOff size={19} aria-label="主图加载失败" />
        : <img src={src} alt="" loading="lazy" className="h-full w-full object-contain" onError={() => setFailed(true)} />}
    </span>
  );
}

export function ProductsPage() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const stockCommand = useInventoryCommand();
  const [saleDirty, setSaleDirty] = useState(false);
  const [advancedColumns, setAdvancedColumns] = useState(false);
  const [failedImages, setFailedImages] = useState<Set<string>>(new Set());
  const [editVersion, setEditVersion] = useState("");
  const [keyword, setKeyword] = useState("");
  const keywordRef = useRef<HTMLInputElement>(null);
  const [categoryId, setCategoryId] = useState("");
  const [status, setStatus] = useState<"all" | "active" | "inactive">("all");
  const [supplierId, setSupplierId] = useState("");
  const [lowStock, setLowStock] = useState(false);
  const [page, setPage] = useState(1);
  const pageSize = 20;
  const [selected, setSelected] = useState<string[]>([]);
  const [params, setParams] = useSearchParams();
  const detailId = params.get("product_id");
  const activeSection = PRODUCT_SECTIONS.find((section) => section.key === params.get("section"))?.key ?? "overview";
  const [editMode, setEditMode] = useState(false);
  const [editForm, setEditForm] = useState({ payment_provider: "stripe", name: "", price_cents: "0", currency: "USD", category_id: "", safety_stock: "5", weight_g: "0", description: "", hs_code: "", country_of_origin: "", names: {} as Record<string, string>, descriptions: {} as Record<string, string> });
  const [newOpen, setNewOpen] = useState(false);
  const [newForm, setNewForm] = useState<NewProduct>(emptyNew);
  const [varForm, setVarForm] = useState<VarForm>(emptyVar);
  const [editingVar, setEditingVar] = useState<ErpVariant | null>(null);
  const [showVarForm, setShowVarForm] = useState(false);
  const [schemaOpen, setSchemaOpen] = useState(false);
  const [matrixOpen, setMatrixOpen] = useState(false);
  const [matrixLines, setMatrixLines] = useState("颜色=\n尺码=");
  const [matrixPrefix, setMatrixPrefix] = useState("");
  const [matrixPrice, setMatrixPrice] = useState("0");
  const [matrixStock, setMatrixStock] = useState("0");
  const [matrixSafetyStock, setMatrixSafetyStock] = useState("5");
  const [matrixDraftRows, setMatrixDraftRows] = useState<MatrixDraftRow[]>([]);
  const [matrixBulkPrice, setMatrixBulkPrice] = useState("");
  const [matrixBulkStock, setMatrixBulkStock] = useState("");
  const [matrixError, setMatrixError] = useState("");
  const [skuKeyword, setSkuKeyword] = useState("");
  const [skuStatus, setSkuStatus] = useState<"all" | "ready" | "attention" | "inactive">("all");
  const [uploading, setUploading] = useState(false);
  const [dragIdx, setDragIdx] = useState<number | null>(null);
  const [adjustOpen, setAdjustOpen] = useState(false);
  const [adjustForm, setAdjustForm] = useState<{ qty: string; type: "in" | "out" | "adjust"; reason: string; variant_id: string }>({ qty: "1", type: "in", reason: "", variant_id: "" });
  const [batchOpen, setBatchOpen] = useState(false);
  const [batchKind, setBatchKind] = useState<"category" | "price" | null>(null);
  const [batchCat, setBatchCat] = useState("");
  const [batchPrice, setBatchPrice] = useState("0");
  const [batchCurrency, setBatchCurrency] = useState("USD");
  const galleryRef = useRef<HTMLInputElement>(null);
  const varImgRef = useRef<HTMLInputElement>(null);
  const importRef = useRef<HTMLInputElement>(null);

  // Reset only when changing products, not when refreshing data or switching sections.
  useEffect(() => {
    setSchemaOpen(false);
    setEditMode(false);
    setVarForm(emptyVar);
    setEditingVar(null);
    setShowVarForm(false);
    setMatrixOpen(false);
    setMatrixDraftRows([]);
    setMatrixError("");
    setSkuKeyword("");
    setSkuStatus("all");
    setAdjustOpen(false);
    setAdjustForm({ qty: "1", type: "in", reason: "", variant_id: "" });
  }, [detailId]);

  const hasDetailDraft = !!detailId && (editMode || matrixOpen || showVarForm || schemaOpen || saleDirty);
  useEffect(() => { setSelected([]); setBatchKind(null); }, [keyword, categoryId, status, supplierId, lowStock, page]);
  useEffect(() => {
    const guard = (event: MouseEvent) => {
      const link = (event.target as Element).closest('a[href]');
      if (hasDetailDraft && link && !window.confirm("当前商品有未保存内容，确认离开？")) { event.preventDefault(); event.stopPropagation(); }
    };
    document.addEventListener("click", guard, true);
    return () => document.removeEventListener("click", guard, true);
  }, [hasDetailDraft]);
  useEffect(() => {
    if (!hasDetailDraft) return;
    const warnBeforeUnload = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", warnBeforeUnload);
    return () => window.removeEventListener("beforeunload", warnBeforeUnload);
  }, [hasDetailDraft]);

  const qk = ["erp", "products", keyword, categoryId, status, supplierId, lowStock, page];
  const { data, isLoading, isError, isFetching, dataUpdatedAt, refetch } = useQuery({ queryKey: qk, queryFn: () => erpApi(api).products({
    keyword: keyword || undefined,
    category_id: categoryId || undefined,
    supplier_id: supplierId || undefined,
    active: status === "all" ? undefined : status === "active",
    low_stock_only: lowStock,
    page, page_size: pageSize,
  }), enabled: !detailId, refetchInterval: 10_000, refetchIntervalInBackground: false });
  const { data: cats, isError: categoriesError, refetch: retryCategories } = useQuery({ queryKey: ["erp", "categories"], queryFn: () => erpApi(api).categories() });
  const { data: sups, isError: suppliersError, refetch: retrySuppliers } = useQuery({ queryKey: ["erp", "product-suppliers"], queryFn: async () => {
    const suppliers = []; let page = 1;
    while (true) { const result = await erpApi(api).suppliers({ page, page_size: 100 }); suppliers.push(...result.suppliers); if (suppliers.length >= result.total || !result.suppliers.length) break; page++; }
    return { suppliers };
  } });
  const { data: detail, isLoading: detailLoading, isError: detailError, isFetching: detailFetching, refetch: refetchDetail } = useQuery({
    queryKey: ["erp", "product", detailId],
    queryFn: () => erpApi(api).product(detailId!),
    enabled: !!detailId,
    retry: false,
  });

  const invalidate = () => qc.invalidateQueries({ queryKey: ["erp"] });
  const err = (e: unknown, fb: string) => toast.err(e instanceof ApiClientError ? e.message : fb);
  const selSet = new Set(selected);
  const toggle = (id: string) => setSelected((s) => s.includes(id) ? s.filter((x) => x !== id) : [...s, id]);
  const toggleAll = () => setSelected(items.length > 0 && items.every((p) => selSet.has(p.id)) ? [] : items.map((p) => p.id));
  const clearSel = () => setSelected([]);
  const items = data?.items ?? [];
  const pageSkuCount = items.reduce((total, product) => total + product.variant_count, 0);
  const pageActiveSkuCount = items.reduce((total, product) => total + product.active_variant_count, 0);
  const storefrontReadyCount = items.filter((product) => product.storefront_ready).length;
  const pageLowStockCount = items.filter((product) => product.low_stock).length;
  const hasFilters = Boolean(keyword || categoryId || status !== "all" || supplierId || lowStock);
  const resetFilters = () => {
    setKeyword("");
    setCategoryId("");
    setStatus("all");
    setSupplierId("");
    setLowStock(false);
    setPage(1);
    keywordRef.current?.focus();
  };
  const hasResults = !!data && !isError;
  const metrics = [
    { label: "SPU 商品总数", count: data?.total, icon: Boxes, tone: "bg-blue-50 text-accent" },
    { label: "本页 SKU", count: pageSkuCount, icon: Layers3, tone: "bg-violet-50 text-violet-700", note: `已启用 ${pageActiveSkuCount}` },
    { label: "本页已上架有货 SPU", count: storefrontReadyCount, icon: PackageCheck, tone: "bg-emerald-50 text-emerald-700" },
    { label: "本页低库存 SPU", count: pageLowStockCount, icon: TriangleAlert, tone: "bg-amber-50 text-amber-700" },
  ];
  const stockSnapshot = useQuery({ queryKey: ["erp", "inventory-snapshot", detailId, adjustForm.variant_id],
    queryFn: () => erpApi(api).inventorySnapshot({product_id: detailId!, variant_id: adjustForm.variant_id || undefined}),
    enabled: adjustOpen && !!detailId && (!detail?.variants.length || !!adjustForm.variant_id), retry: false, refetchOnWindowFocus: false });
  const newTradeErrors = tradeFieldErrors(newForm.hs_code, newForm.country_of_origin);
  const editTradeErrors = tradeFieldErrors(editForm.hs_code, editForm.country_of_origin);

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
    let completed = 0;
    try {
      for (const f of Array.from(files)) { await uploadFile(`/v1/erp/products/${detailId}/images`, f); completed++; }
      invalidate();
      toast.ok(`已上传 ${files.length} 张图片`);
    } catch (e) {
      toast.err(`已成功 ${completed} 张；${e instanceof Error ? e.message : "上传失败"}`);
    } finally {
      setUploading(false);
      invalidate();
      if (galleryRef.current) galleryRef.current.value = "";
    }
  }

  async function onVariantImage(file: File | undefined) {
    if (!file || !editingVar || !detailId) return;
    setUploading(true);
    try {
      const url = await uploadFile(`/v1/erp/variants/${editingVar.id}/image?draft=true`, file);
      setVarForm(old => ({ ...old, image_url: url }));
      toast.ok("图片已暂存，保存 SKU 后生效；取消不改变原图");
    } catch (e) {
      toast.err(e instanceof Error ? e.message : "上传失败");
    }
    setUploading(false);
    if (varImgRef.current) varImgRef.current.value = "";
  }

  const create = useMutation({
    mutationFn: () => erpApi(api).createProduct({
      name: newForm.name, price_cents: Number(newForm.price_cents),
      payment_provider: newForm.payment_provider, currency: newForm.currency, category_id: newForm.category_id,
      option_names: newForm.option_names.split(/[,，]/).map((s) => s.trim()).filter(Boolean),
      stock: Number(newForm.stock), safety_stock: Number(newForm.safety_stock),
      purchase_price_cents: Number(newForm.purchase_price_cents),
      barcode: newForm.barcode, description: newForm.description,
      image_url: newForm.image_url,
      hs_code: newForm.hs_code.trim(),
      country_of_origin: newForm.country_of_origin.trim().toUpperCase(),
      names: Object.fromEntries(Object.entries(newForm.names).filter(([, v]) => v.trim())),
      descriptions: Object.fromEntries(Object.entries(newForm.descriptions).filter(([, v]) => v.trim())),
      active: newForm.active,
    }),
    onSuccess: (r) => { invalidate(); toast.ok(`商品已创建 ${r.id.slice(0, 8)}…`); setNewOpen(false); setNewForm(emptyNew); },
    onError: (e) => err(e, "创建失败"),
  });
  const saveVariant = useMutation({
    mutationFn: (b: Record<string, unknown>) => editingVar
      ? erpApi(api).updateVariant(detailId!, editingVar.id, Object.fromEntries(Object.entries(b).filter(([key]) => key !== "stock")))
      : erpApi(api).createVariant(detailId!, b),
    onSuccess: () => { invalidate(); toast.ok(editingVar ? "规格已更新" : "规格已添加"); setVarForm(emptyVar); setEditingVar(null); setShowVarForm(false); },
    onError: (e) => err(e, "规格保存失败"),
  });
  const createMatrix = useMutation({
    mutationFn: async () => {
      if (!detailId) throw new Error("请先选择 SPU");
      if (!matrixDraftRows.length) throw new Error("请先生成 SKU 预览");
      if (matrixInputErrors.length) throw new Error(matrixInputErrors[0]);
      setMatrixError("");
      const dimensions = parseMatrixDimensions(matrixLines);
      if (matrixBlockingIssues.length > 0) throw new Error(matrixBlockingIssues[0]);
      const result = await erpApi(api).createVariantMatrix(detailId, {
        option_names: dimensions.map((dimension) => dimension.name),
        variants: matrixDraftRows.map(({ rowId: _rowId, ...row }) => ({
          ...row,
          sku: row.sku.trim().toUpperCase(),
          price_cents: Number(row.price_cents), stock: Number(row.stock),
          safety_stock: Number(row.safety_stock), weight_g: Number(row.weight_g),
        })),
      });
      return result.created;
    },
    onSuccess: (count) => {
      invalidate();
      toast.ok(`已生成 ${count} 个 SKU`);
      setMatrixOpen(false);
      setMatrixDraftRows([]);
    },
    onError: (e) => {
      setMatrixError(e instanceof Error ? e.message : "SKU 矩阵提交失败");
      invalidate();
    },
  });
  const saveProduct = useMutation({
    mutationFn: () => erpApi(api).updateProduct(detailId!, {
      expected_version: editVersion,
      name: editForm.name, price_cents: Number(editForm.price_cents),
      payment_provider: editForm.payment_provider, currency: editForm.currency, category_id: editForm.category_id,
      safety_stock: Number(editForm.safety_stock),
      weight_g: Number(editForm.weight_g), description: editForm.description,
      hs_code: editForm.hs_code.trim(),
      country_of_origin: editForm.country_of_origin.trim().toUpperCase(),
      names: editForm.names,
      descriptions: editForm.descriptions,
    }),
    onSuccess: () => { invalidate(); toast.ok("商品信息已更新"); setEditMode(false); },
    onError: (e) => err(e, "保存失败"),
  });
  const adjustStock = useMutation({
    mutationFn: () => stockCommand.run({
      ...(adjustForm.type === "adjust" ? {expected_qty: stockSnapshot.data?.qty, expected_locked_qty: stockSnapshot.data?.locked_qty} : {}),
      product_id: detailId!, qty: Number(adjustForm.qty),
      type: adjustForm.type, reason: adjustForm.reason, variant_id: adjustForm.variant_id || undefined,
    }, erpApi(api).movement),
    onSuccess: () => {
      invalidate();
      toast.ok("库存已调整");
      setAdjustOpen(false);
      setAdjustForm({ qty: "1", type: "in", reason: "", variant_id: "" });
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
    setParams((previous) => {
      const next = new URLSearchParams(previous);
      next.set("product_id", p.id);
      next.set("section", "overview");
      return next;
    });
  };
  const detailBusy = createMatrix.isPending || saveProduct.isPending || saveVariant.isPending ||
    adjustStock.isPending || delVariant.isPending || delImage.isPending || setPrimary.isPending || reorder.isPending || uploading;
  const closeDetail = () => {
    if (detailBusy) return;
    if (hasDetailDraft && !window.confirm("当前商品有未保存的编辑，确认放弃并返回商品列表？")) return;
    setParams((previous) => {
      const next = new URLSearchParams(previous);
      next.delete("product_id");
      next.delete("section");
      return next;
    });
  };
  const startProductEdit = () => {
    if (!detail) return;
    const p = detail.product;
    setEditVersion(String(p.edit_version ?? ""));
    setEditForm({
      payment_provider: String(p.payment_provider ?? "waffo"),
      name: String(p.name ?? ""), price_cents: String(p.price_cents ?? 0), currency: String(p.currency ?? "USD"),
      category_id: String(p.category_id ?? ""), safety_stock: String(p.default_safety_stock ?? 5), weight_g: String(p.weight_g ?? 0),
      description: String(p.description ?? ""), hs_code: String(p.hs_code ?? ""), country_of_origin: String(p.country_of_origin ?? "").toUpperCase(),
      names: { ...((p.names as Record<string, string>) ?? {}) }, descriptions: { ...((p.descriptions as Record<string, string>) ?? {}) },
    });
    setEditMode(true);
  };
  const dims = (detail?.product.option_names ?? []) as string[];
  const gallery = detail?.images ?? [];
  const productPrice = Number(detail?.product.price_cents ?? 0);
  const productCurrency = String(detail?.product.currency ?? "USD");
  const matrixDimensions = parseMatrixDimensions(matrixLines);
  const matrixInputErrors = [
    ...matrixSourceErrors(matrixLines),
    ...((detail?.variants.length ?? 0) > 0 && (dims.length !== matrixDimensions.length || dims.some((name, index) => name !== matrixDimensions[index]?.name))
      ? ["已有 SKU 时不能变更规格维度或顺序；请沿用当前维度"] : []),
  ];
  const existingSkuKeys = new Set((detail?.variants ?? []).map((variant) => variant.sku.trim().toLocaleLowerCase()));
  const existingCombinationKeys = new Set((detail?.variants ?? []).map((variant) =>
    matrixDimensions.map((dimension) => String(variant.options[dimension.name] ?? "").trim().toLocaleLowerCase()).join("\u0000")));
  const matrixCombinationKeys = new Set<string>();
  const matrixBlockingIssues = matrixDraftRows.flatMap((row, index) => {
    const issues: string[] = [];
    const sku = row.sku.trim();
    const numberFields: Array<[string, string]> = [
      ["价格", row.price_cents], ["库存", row.stock], ["安全库存", row.safety_stock], ["重量", row.weight_g],
    ];
    if (!SKU_RE.test(sku)) issues.push(`第 ${index + 1} 行 SKU 仅支持 1-64 位字母、数字、点、横线和下划线`);
    if (existingSkuKeys.has(sku.toLocaleLowerCase())) issues.push(`第 ${index + 1} 行 SKU 已存在`);
    const duplicateSku = matrixDraftRows.findIndex((candidate) => candidate.rowId !== row.rowId && candidate.sku.trim().toLocaleLowerCase() === sku.toLocaleLowerCase());
    if (duplicateSku >= 0) issues.push(`第 ${index + 1} 行 SKU 与第 ${duplicateSku + 1} 行重复`);
    matrixDimensions.forEach((dimension) => {
      if (!String(row.options[dimension.name] ?? "").trim()) issues.push(`第 ${index + 1} 行缺少规格 ${dimension.name}`);
    });
    const combinationKey = matrixDimensions.map((dimension) => String(row.options[dimension.name] ?? "").trim().toLocaleLowerCase()).join("\u0000");
    if (matrixCombinationKeys.has(combinationKey)) issues.push(`第 ${index + 1} 行规格组合重复`);
    if (existingCombinationKeys.has(combinationKey)) issues.push(`第 ${index + 1} 行规格组合已存在`);
    matrixCombinationKeys.add(combinationKey);
    numberFields.forEach(([label, value]) => {
      if (!/^\d+$/.test(value) || Number(value) > 2147483647) issues.push(`第 ${index + 1} 行${label}必须是 0–2147483647 的整数`);
    });
    if (row.active && Number(row.price_cents) === 0 && productPrice <= 0) issues.push(`第 ${index + 1} 行启用前需要有效售价`);
    return issues;
  });
  const matrixWarnings = matrixDraftRows.reduce((count, row) => count + (row.active && Number(row.stock) === 0 ? 1 : 0) + (!row.image_url ? 1 : 0), 0);
  const checkedVariants = (detail?.variants ?? []).map((variant) => {
    const readiness = variantReadiness(variant, dims, productPrice);
    if (failedImages.has(variant.image_url)) readiness.warnings.push("图片加载失败");
    return {variant, readiness};
  });
  const activeVariantCount = checkedVariants.filter(({ variant }) => variant.active).length;
  const readyVariantCount = checkedVariants.filter(({ variant, readiness }) => variant.active && readiness.blocking.length === 0 && readiness.warnings.length === 0).length;
  const attentionVariantCount = checkedVariants.filter(({ readiness }) => readiness.blocking.length > 0 || readiness.warnings.length > 0).length;
  const visibleVariants = checkedVariants.filter(({ variant, readiness }) => {
    const keywordMatch = !skuKeyword.trim() || variant.sku.toLocaleLowerCase().includes(skuKeyword.trim().toLocaleLowerCase())
      || Object.values(variant.options).some((value) => String(value).toLocaleLowerCase().includes(skuKeyword.trim().toLocaleLowerCase()));
    const statusMatch = skuStatus === "all"
      || (skuStatus === "ready" && variant.active && readiness.blocking.length === 0 && readiness.warnings.length === 0)
      || (skuStatus === "attention" && (readiness.blocking.length > 0 || readiness.warnings.length > 0))
      || (skuStatus === "inactive" && !variant.active);
    return keywordMatch && statusMatch;
  });

  function buildMatrixPreview() {
    if (matrixInputErrors.length > 0) {
      toast.err(matrixInputErrors[0]);
      return;
    }
    setMatrixError("");
    const combinations = matrixCombinations(matrixDimensions);
    const prefix = matrixPrefix.trim().replace(/\s+/g, "-").toUpperCase();
    if (!prefix || !SKU_RE.test(prefix) || prefix.length > 60) {
      toast.err("SKU 前缀限 60 位字母、数字、点、横线和下划线");
      return;
    }
    if (combinations.length > 100) {
      toast.err("一次最多生成 100 个 SKU，请减少规格值");
      return;
    }
    const newCombinations = combinations.filter(options => !existingCombinationKeys.has(matrixDimensions.map(d => options[d.name].trim().toLocaleLowerCase()).join("\u0000")));
    if (!newCombinations.length) { toast.err("这些组合已存在，无需重复创建"); return; }
    setMatrixDraftRows(newCombinations.map((options, index) => ({
      rowId: `${Date.now()}-${index}`,
      barcode: "",
      sku: `${prefix}-${String(index + 1 + (detail?.variants.length || 0)).padStart(3, "0")}`,
      options,
      price_cents: matrixPrice,
      stock: matrixStock,
      safety_stock: matrixSafetyStock,
      weight_g: "0",
      image_url: "",
      active: true,
    })));
  }

  function patchMatrixRow(rowId: string, patch: Partial<MatrixDraftRow>) {
    setMatrixDraftRows((rows) => rows.map((row) => row.rowId === rowId ? { ...row, ...patch } : row));
  }

  function applyMatrixBulk(field: "price_cents" | "stock", value: string) {
    if (!/^\d+$/.test(value) || Number(value) > 2147483647) {
      toast.err(field === "price_cents" ? "批量价格必须是非负整数" : "批量库存必须是非负整数");
      return;
    }
    setMatrixDraftRows((rows) => rows.map((row) => ({ ...row, [field]: value })));
  }

  const variantFormIssues = (() => {
    const issues: string[] = [];
    const sku = varForm.sku.trim();
    if (!sku || sku.length > 64) issues.push("SKU 编码需为 1–64 位");
    if ((detail?.variants ?? []).some((variant) => variant.id !== editingVar?.id && variant.sku.trim().toLocaleLowerCase() === sku.toLocaleLowerCase())) issues.push("SKU 编码已存在");
    dims.forEach((dimension) => { if (!String(varForm.options[dimension] ?? "").trim()) issues.push(`请填写${dimension}`); });
    ([varForm.price_cents, varForm.stock, varForm.safety_stock, varForm.weight_g]).forEach((value) => {
      if (!/^\d+$/.test(value)) issues.push("价格、库存、安全库存和重量必须是非负整数");
    });
    return [...new Set(issues)];
  })();

  const submitBatchValue = () => {
    if (batchKind === "category") batch.mutate({ action: "set_category", ids: selected, category_id: batchCat });
    else batch.mutate({ action: "set_price", ids: selected, price_cents: Number(batchPrice), currency: batchCurrency });
  };

  return (
    <div className="space-y-4" data-unsaved={hasDetailDraft ? "true" : undefined}>
      {!detailId && <>
      <PageHeader title="SPU / SKU 商品中心" desc="按规格维护价格与库存，配送范围以销售与交付规则为准。"
        actions={<div className="flex flex-wrap items-center justify-end gap-2">
          <span className="mr-1 text-xs text-dim">每 10 秒同步{dataUpdatedAt ? ` · ${new Date(dataUpdatedAt).toLocaleTimeString()}` : ""}</span>
          <Button variant="ghost" disabled={isFetching} onClick={() => refetch()}>
            <RefreshCw aria-hidden size={15} className={isFetching ? "motion-safe:animate-spin" : ""} />
            {isFetching ? "同步中…" : "立即同步"}
          </Button>
          <Button onClick={() => setNewOpen(true)}><Plus aria-hidden size={16} />新建 SPU</Button>
        </div>} />

      <dl aria-label="当前商品筛选结果" className="grid grid-cols-4 divide-x divide-border rounded-xl border border-border bg-panel py-3 shadow-sm">
        {metrics.map(({ label, count, icon: Icon, tone, note }) => (
          <div key={label} className="grid grid-cols-[auto_1fr] items-center gap-x-2 px-3 xl:gap-x-3 xl:px-5">
            <dt className="contents">
              <span className={`row-span-2 grid h-9 w-9 place-items-center rounded-lg ${tone}`}><Icon aria-hidden size={19} /></span>
              <span className="text-xs text-dim">{label}</span>
            </dt>
            <dd>
              <span className="tnum text-[22px] font-semibold leading-tight">{hasResults ? count : isLoading ? "…" : "—"}</span>
              {hasResults && note && <span className="ml-2 text-xs text-dim">{note}</span>}
            </dd>
          </div>
        ))}
      </dl>

      <Card bodyClass="p-4">
        {categoriesError && <p role="alert" className="mb-2 text-sm text-err">分类加载失败。<button onClick={() => retryCategories()} className="underline">重新加载分类</button></p>}
        {suppliersError && <p role="alert" className="mb-2 text-sm text-err">供应商加载失败。<button onClick={() => retrySuppliers()} className="underline">重新加载供应商</button></p>}
        <div role="search" aria-label="筛选商品" className="grid grid-cols-[minmax(9rem,2fr)_minmax(6rem,1fr)_6rem_minmax(7rem,1fr)_auto_auto] items-center gap-2.5 xl:gap-3">
          <div className="relative">
            <Search size={16} aria-hidden className="pointer-events-none absolute left-3 top-1/2 -translate-y-1/2 text-dim" />
            <input ref={keywordRef} type="search" aria-label="搜索商品名" value={keyword} onChange={(e) => { setKeyword(e.target.value); setPage(1); }}
              className={`${inputCls} pl-9`} placeholder="搜索商品名…" />
          </div>
          <select aria-label="商品分类" className={`${selectCls} min-w-0`} value={categoryId} onChange={(e) => { setCategoryId(e.target.value); setPage(1); }}>
            <option value="">全部分类</option>
            {(cats?.categories ?? []).map((c: CategoryRow) => <option key={c.id} value={c.id}>{c.name}</option>)}
          </select>
          <select aria-label="商品状态" className={selectCls} value={status} onChange={(e) => { setStatus(e.target.value as typeof status); setPage(1); }}>
            <option value="all">全部状态</option>
            <option value="active">在售</option>
            <option value="inactive">下架</option>
          </select>
          <select aria-label="供应商" className={`${selectCls} min-w-0`} value={supplierId} onChange={(e) => { setSupplierId(e.target.value); setPage(1); }}>
            <option value="">全部供应商</option>
            {(sups?.suppliers ?? []).map((s) => <option key={s.id} value={s.id}>{s.name}</option>)}
          </select>
          <label className="flex cursor-pointer items-center gap-1.5 text-sm" title="库存已触及安全库存线">
            <input type="checkbox" className="h-4 w-4 accent-accent" checked={lowStock} onChange={(e) => { setLowStock(e.target.checked); setPage(1); }} />
            仅看低库存
          </label>
          <Button variant="ghost" onClick={resetFilters} disabled={!hasFilters}><RotateCcw size={15} aria-hidden />重置</Button>
        </div>
        <div className="mt-3 flex items-center gap-2">
          <span role="status" className="mr-auto text-sm text-dim">
            {hasResults && <>{hasFilters ? "筛选结果" : "全部商品"} · 共 <b className="tnum font-semibold text-text">{data.total}</b> 件</>}
          </span>
          <Button variant="ghost" aria-pressed={advancedColumns} onClick={() => setAdvancedColumns(v => !v)}>
            <Columns3 aria-hidden size={15} />{advancedColumns ? "收起经营明细" : "展开经营明细"}
          </Button>
          <Button variant="ghost" onClick={exportCsv}><Download aria-hidden size={15} />导出 CSV</Button>
          <Button variant="ghost" onClick={() => importRef.current?.click()}><Upload aria-hidden size={15} />导入 CSV</Button>
          <input ref={importRef} type="file" accept=".csv,text/csv" className="hidden"
            onChange={(e) => { const f = e.target.files?.[0]; if (f) importCsv(f); if (importRef.current) importRef.current.value = ""; }} />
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
        cols={([
          { key: "sel", className: "w-10 !pr-0", label: <input aria-label="选择当前页全部商品" type="checkbox"
            className="h-4 w-4 align-middle accent-accent" ref={el => { if (el) el.indeterminate = items.some(p => selSet.has(p.id)) && !items.every(p => selSet.has(p.id)); }}
            checked={items.length > 0 && items.every(p => selSet.has(p.id))} onChange={toggleAll} />,
            render: (p) => <input aria-label={`选择商品 ${p.name}`} className="h-4 w-4 align-middle accent-accent" type="checkbox" checked={selSet.has(p.id)} onChange={() => toggle(p.id)} /> },
          { key: "name", label: "SPU 商品", className: "min-w-44 max-w-sm lg:max-xl:w-[27%] xl:min-w-64", render: (p) => (
            <div className="flex items-center gap-2.5">
              <ProductThumbnail key={p.image_url} src={p.image_url} />
              <span className="min-w-0"><span title={p.name} className="line-clamp-2 font-medium [overflow-wrap:anywhere]">{p.name}</span>
                <span title={p.id} className="text-xs text-dim">SPU · {p.id.slice(0, 8)}</span></span>
            </div>) },
          { key: "sku", label: "SKU", className: "min-w-32 xl:min-w-40", render: (p) => (
            <div><span className="font-semibold">{p.variant_count}</span>
              <span className="ml-1 text-xs text-dim">个</span>
              <p className="text-[11px] text-dim">启用 {p.active_variant_count} · 有货 {p.in_stock_variant_count ?? 0} · 可用库存 {p.variant_stock}</p></div>) },
          { key: "price", label: "SKU 售价范围", className: "min-w-24", render: (p) => `${fmtMoney(p.min_price_cents ?? p.price_cents, p.currency)}${p.max_price_cents !== p.min_price_cents ? ` – ${fmtMoney(p.max_price_cents ?? p.price_cents, p.currency)}` : ""}` },
          { key: "stock", label: "库存", render: (p) => <span className={p.low_stock ? "font-semibold text-err" : ""}>{p.stock}<small className="ml-1 text-dim">{p.stock_source === "sku" ? "SKU" : "SPU"}</small></span> },
          { key: "safety", label: "安全库存", render: (p) => p.safety_stock },
          { key: "sales", label: "近30日销量", render: (p) => p.sales_30d },
          { key: "transit", label: "在途", render: (p) => p.in_transit > 0 ? <span className="text-accent">{p.in_transit}</span> : "—" },
          { key: "repl", label: "补货紧急度", render: (p) => <Badge tone={replTone(p.replenishment)}>{replLabel(p.replenishment)}</Badge> },
          { key: "listing", label: "渠道分发", render: (p) => <Badge tone={listingTone(p.listing_status)}>{listingLabel(p.listing_status)}</Badge> },
          { key: "storefront", label: "商城状态", render: (p) => <Badge tone={p.storefront_ready ? "accent" : "warn"}>{!p.active ? "已下架" : p.storefront_ready ? "已上架 · 有货" : "已上架 · 待检查"}</Badge> },
          { key: "purchase", label: "采购价", render: (p) => p.purchase_price_cents ? fmtMoney(p.purchase_price_cents, p.currency) : "—" },
          { key: "barcode", label: "条码", render: (p) => p.barcode || "—" },
          { key: "active", label: "状态", render: (p) => <Badge tone={p.active ? "accent" : "neutral"}>{p.active ? "在售" : "下架"}</Badge> },
          { key: "op", label: "操作", className: "sticky right-0 bg-panel shadow-[-1px_0_0_#e3e9f1]", render: (p) =>
            <button className="py-1.5 font-medium text-accent hover:underline" onClick={() => openDetail(p)}>管理 SPU / SKU</button> },
        ] satisfies Col<ErpProduct>[]).filter(column => advancedColumns || !["safety", "sales", "transit", "repl", "listing", "purchase", "barcode", "active"].includes(column.key)).map(column => ({...column, className: `${column.className ?? ""} ${["name", "sku", "price"].includes(column.key) ? "" : "whitespace-nowrap"}`}))}
        rows={items}
        loading={isLoading}
        error={isError ? "商品列表加载失败" : null}
        onRetry={() => refetch()}
        empty={hasFilters ? "没有匹配的商品，请修改或重置筛选条件" : "暂无商品，点击右上角新建"}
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
      </>}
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
          <Field label="收款渠道"><select aria-label="收款渠道" className={selectCls} value={newForm.payment_provider}
            onChange={(e) => setNewForm({ ...newForm, payment_provider: e.target.value })}>
            <option value="stripe">Stripe</option><option value="waffo">Waffo（需配置商品收款映射）</option>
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
          <Field label="HS 编码（可选）"><input className={inputCls} inputMode="numeric"
            value={newForm.hs_code} onChange={(e) => setNewForm({ ...newForm, hs_code: e.target.value.replace(/[.\-\s]/g, "") })}
            placeholder="6-10 位数字，例如 8471300000" aria-describedby="new-product-trade-help" />
            {newTradeErrors.hs && <p className="mt-1 text-xs text-err" role="alert">{newTradeErrors.hs}</p>}</Field>
          <Field label="原产国（可选）"><input className={inputCls} maxLength={2}
            value={newForm.country_of_origin} onChange={(e) => setNewForm({ ...newForm, country_of_origin: e.target.value.toUpperCase().replace(/[^A-Z]/g, "") })}
            placeholder="ISO alpha-2，例如 CN" aria-describedby="new-product-trade-help" />
            {newTradeErrors.country && <p className="mt-1 text-xs text-err" role="alert">{newTradeErrors.country}</p>}</Field>
          <p id="new-product-trade-help" className="col-span-2 -mt-1 text-xs text-dim">报关资料来自真实商品主档；不确定时请留空，不要猜填。</p>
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
          <Button onClick={() => create.mutate()} disabled={!newForm.name.trim() || !!newTradeErrors.hs || !!newTradeErrors.country || create.isPending}>创建</Button>
        </div>
      </Modal>

      {/* 零售商品工作页：可直达、可刷新，分区切换保留尚未提交的编辑。 */}
      {detailId && <section aria-label="商品工作页" className="min-w-0">
        <PageHeader title={detail?.product.name ?? "商品工作页"}
          desc={<span className="break-all">SPU · {detailId} · 零售商品与规格管理</span>}
          actions={<>
            <Button variant="ghost" disabled={detailBusy} onClick={closeDetail}>返回商品列表</Button>
            <Button variant="ghost" disabled={detailFetching || detailBusy} onClick={() => refetchDetail()}>{detailFetching ? "刷新中…" : "刷新商品"}</Button>
          </>} />
        <nav aria-label="商品管理分区" className="mb-4 flex flex-wrap gap-2">
          {PRODUCT_SECTIONS.map((section) => (
            <button key={section.key} type="button" aria-pressed={activeSection === section.key}
              onClick={() => setParams((previous) => {
                const next = new URLSearchParams(previous);
                next.set("section", section.key);
                return next;
              }, { replace: true })}
              className={`rounded-lg border px-4 py-2 text-sm ${activeSection === section.key ? "border-accent bg-accent text-white" : "border-border bg-panel text-dim hover:text-text"}`}>
              {section.label}{section.key === "sku" && detail ? ` · ${detail.variants.length}` : ""}
            </button>
          ))}
        </nav>
        {hasDetailDraft && <p className="mb-4 text-xs text-dim" role="status">有未保存的编辑 · 分区切换会保留草稿；离开页面前请保存或取消。</p>}
        {detailLoading && <Loading label="正在读取商品与 SKU…" />}
        {detailError && <ErrorBox msg="商品加载失败，商品可能已删除或当前账号无权访问。请重试或返回列表。" onRetry={() => refetchDetail()} />}
        {!detailLoading && !detailError && detail && (
          <div className="space-y-5">
            <div hidden={activeSection !== "sale"}><ProductSalePolicy key={detailId} id={detailId} product={detail.product} refresh={refetchDetail} onDirtyChange={setSaleDirty} /></div>
            {/* 基本信息（只读摘要 / 编辑表单） */}
            <div hidden={activeSection !== "overview"} className="rounded-xl border border-border bg-panel p-4 sm:p-5">
              <div className="mb-2 flex items-center justify-between">
                <h3 className="text-sm font-semibold">基本信息</h3>
                {!editMode
                  ? <div className="flex gap-2">
                      <Button variant="ghost" onClick={() => setAdjustOpen(true)}>调整库存</Button>
                      <Button variant="ghost" onClick={startProductEdit}>编辑</Button>
                    </div>
                  : <div className="flex gap-2">
                      <Button variant="ghost" onClick={() => setEditMode(false)}>取消</Button>
                      <Button onClick={() => saveProduct.mutate()} disabled={!!editTradeErrors.hs || !!editTradeErrors.country || saveProduct.isPending}>保存</Button>
                    </div>}
              </div>
              {editMode ? (
                <div className="grid grid-cols-2 gap-x-3">
                  <Field label="商品名 *" className="col-span-2"><input aria-label="商品名" className={inputCls} value={editForm.name}
                    onChange={(e) => setEditForm({ ...editForm, name: e.target.value })} /></Field>
                  <Field label="SPU 默认售价（分，SKU 为 0 时继承）"><input aria-label="商品售价（分）" type="number" className={inputCls} value={editForm.price_cents}
                    onChange={(e) => setEditForm({ ...editForm, price_cents: e.target.value })} /></Field>
                  <Field label="币种"><select className={selectCls} value={editForm.currency}
                    onChange={(e) => setEditForm({ ...editForm, currency: e.target.value })}>
                    {["USD", "EUR", "JPY", "GBP", "HKD", "CNY"].map((c) => <option key={c}>{c}</option>)}
                  </select></Field>
                  <Field label="收款渠道"><select aria-label="收款渠道" className={selectCls} value={editForm.payment_provider}
            onChange={(e) => setEditForm({ ...editForm, payment_provider: e.target.value })}>
            <option value="stripe">Stripe</option><option value="waffo">Waffo（需配置商品收款映射）</option>
          </select></Field>
          <Field label="分类"><select className={selectCls} value={editForm.category_id}
                    onChange={(e) => setEditForm({ ...editForm, category_id: e.target.value })}>
                    <option value="">未分类</option>
                    {(cats?.categories ?? []).map((c: CategoryRow) => <option key={c.id} value={c.id}>{c.name}</option>)}
                  </select></Field>
                  <Field label="SPU 默认安全库存（SKU 独立设置）"><input type="number" className={inputCls} value={editForm.safety_stock}
                    onChange={(e) => setEditForm({ ...editForm, safety_stock: e.target.value })} /></Field>
                  <Field label="默认重量(g，SKU 为 0 时继承)"><input type="number" className={inputCls} value={editForm.weight_g}
                    onChange={(e) => setEditForm({ ...editForm, weight_g: e.target.value })} /></Field>
                  <Field label="HS 编码（可选）"><input className={inputCls} inputMode="numeric"
                    value={editForm.hs_code} onChange={(e) => setEditForm({ ...editForm, hs_code: e.target.value.replace(/[.\-\s]/g, "") })}
                    placeholder="6-10 位数字，例如 8471300000" aria-describedby="edit-product-trade-help" />
                    {editTradeErrors.hs && <p className="mt-1 text-xs text-err" role="alert">{editTradeErrors.hs}</p>}</Field>
                  <Field label="原产国（可选）"><input className={inputCls} maxLength={2}
                    value={editForm.country_of_origin} onChange={(e) => setEditForm({ ...editForm, country_of_origin: e.target.value.toUpperCase().replace(/[^A-Z]/g, "") })}
                    placeholder="ISO alpha-2，例如 CN" aria-describedby="edit-product-trade-help" />
                    {editTradeErrors.country && <p className="mt-1 text-xs text-err" role="alert">{editTradeErrors.country}</p>}</Field>
                  <p id="edit-product-trade-help" className="col-span-2 -mt-1 text-xs text-dim">HS 编码支持 6-10 位数字；原产国使用 ISO 3166-1 alpha-2。未知信息请留空。</p>
                  <Field label="描述" className="col-span-2"><textarea aria-label="商品描述" rows={4} className={inputCls} value={editForm.description}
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
                  <Field label="SPU 默认售价（SKU 可覆盖）"><span className="font-medium">{fmtMoney(detail.product.price_cents as number, String(detail.product.currency ?? "USD"))}</span></Field>
                  <Field label={`${detail.product.stock_source === "sku" ? "SKU" : "SPU"} 库存 / 安全`}><span className="font-medium">{detail.product.stock as number} / {detail.product.safety_stock as number}</span></Field>
                  <Field label="采购价"><span className="font-medium">{detail.product.purchase_price_cents ? fmtMoney(detail.product.purchase_price_cents as number, String(detail.product.currency ?? "USD")) : "未填写"}</span></Field>
                  <Field label="条码"><span className="font-medium">{String(detail.product.barcode ?? "—")}</span></Field>
                  <Field label="默认重量(g，SKU 可覆盖)"><span className="font-medium">{detail.product.weight_g as number}</span></Field>
                  <Field label="HS 编码"><span className="font-medium">{String(detail.product.hs_code ?? "—")}</span></Field>
                  <Field label="原产国"><span className="font-medium">{String(detail.product.country_of_origin ?? "—")}</span></Field>
                  <Field label="规格维度" className="col-span-2"><span className="font-medium">{(detail.product.option_names ?? []).join(" / ") || "无规格"}</span></Field>
                  <Field label="商品描述" className="col-span-2"><p className="whitespace-pre-wrap break-words">{String(detail.product.description || "尚未填写商品描述")}</p></Field>
                </div>
              )}
            </div>

            {/* 商品图册 */}
            <div hidden={activeSection !== "gallery"} className="rounded-xl border border-border bg-panel p-4 sm:p-5">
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
                      title={img.source === "catalog" ? "将主图纳入图册管理" : "拖拽排序"}>
                      <img src={img.url} alt="" className="h-20 w-20 rounded-lg border border-border object-cover" />
                      {img.is_primary && <span className="absolute left-1 top-1 rounded bg-accent px-1 text-[10px] text-white">主图</span>}
                      <p className="max-w-40 text-[11px] text-dim">{detail.variants.filter(v => v.image_url === img.url).length} 个 SKU 引用</p>
                      {img.source === "catalog" && <Button variant="ghost" onClick={async () => { try { await api.post(`/v1/erp/products/${detailId}/images/adopt`, {}); invalidate(); } catch(e) { err(e, "纳入图册失败"); } }}>纳入图册管理</Button>}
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
            <div hidden={activeSection !== "sku"} className="min-w-0 rounded-xl border border-border bg-panel p-4 sm:p-5">
              <div className="mb-3 flex flex-wrap items-end justify-between gap-3">
                <div>
                  <h3 className="text-sm font-semibold">SKU 规格矩阵（{detail.variants.length}）</h3>
                  <p className="text-xs text-dim">先检查完整度，再维护规格、销售价、库存、图片和商城状态</p>
                </div>
                <div className="flex gap-2">
                  {detail.variants.length > 0 && <Button variant="ghost" onClick={() => setSchemaOpen(!schemaOpen)}>调整规格结构</Button>}
                  <Button variant="ghost" disabled={createMatrix.isPending} onClick={() => { setMatrixPrefix(`${String(detail.product.name ?? "SPU").slice(0, 12).replace(/[^A-Za-z0-9_-]/g, "") || "SKU"}-${String(detail.product.id).slice(0, 8)}`); setMatrixLines(dims.length ? dims.map((d) => `${d}=`).join("\n") : "颜色=\n尺码="); setMatrixDraftRows([]); setMatrixError(""); setMatrixOpen((open) => !open); }}>
                    批量构建 SKU
                  </Button>
                  <Button variant="ghost" disabled={createMatrix.isPending} onClick={() => { setEditingVar(null); setVarForm({ ...emptyVar, options: Object.fromEntries(dims.map((d) => [d, ""])) }); setShowVarForm(true); }}>
                    ＋ 单个 SKU
                  </Button>
                </div>
              </div>

              <div className="mb-3 grid grid-cols-2 gap-2 sm:grid-cols-4">
                <div className="rounded-lg border border-border bg-surface px-3 py-2"><p className="text-[11px] text-dim">全部 SKU</p><p className="mt-0.5 text-lg font-semibold">{detail.variants.length}</p></div>
                <div className="rounded-lg border border-border bg-surface px-3 py-2"><p className="text-[11px] text-dim">商城启用</p><p className="mt-0.5 text-lg font-semibold">{activeVariantCount}</p></div>
                <div className="rounded-lg border border-border bg-surface px-3 py-2"><p className="text-[11px] text-dim">启用且资料完整</p><p className="mt-0.5 text-lg font-semibold text-accent">{readyVariantCount}</p></div>
                <div className="rounded-lg border border-border bg-surface px-3 py-2"><p className="text-[11px] text-dim">需要处理</p><p className={`mt-0.5 text-lg font-semibold ${attentionVariantCount ? "text-err" : ""}`}>{attentionVariantCount}</p></div>
              </div>

              {schemaOpen && <VariantSchemaEditor key={detailId} productId={detailId!} dimensions={dims} variants={detail.variants} onClose={() => setSchemaOpen(false)} onSaved={() => { setSchemaOpen(false); invalidate(); toast.ok("规格结构已保存，请核对后重新上架"); }} />}
              {matrixOpen && (
                <fieldset disabled={createMatrix.isPending} className="mb-4 min-w-0 rounded-xl border border-accent/40 bg-surface p-4">
                  <div className="mb-3 flex items-start justify-between gap-3">
                    <div><p className="text-sm font-semibold">构建规格矩阵</p><p className="text-xs text-dim">生成预览不会写入数据；确认无阻断项后再一次性提交</p></div>
                    <Badge tone={matrixBlockingIssues.length ? "err" : matrixDraftRows.length ? "accent" : "neutral"}>
                      {matrixDraftRows.length ? `${matrixDraftRows.length} 行预览` : "待生成预览"}
                    </Badge>
                  </div>
                  <div className="grid gap-3 lg:grid-cols-[1fr_1.4fr]">
                    <DimensionEditor value={matrixLines} onChange={(value) => { setMatrixLines(value); setMatrixDraftRows([]); }} />
                    <div className="grid grid-cols-2 content-start gap-x-3 xl:grid-cols-4">
                      <Field label="SKU 前缀"><input className={inputCls} value={matrixPrefix}
                        onChange={(e) => { setMatrixPrefix(e.target.value); setMatrixDraftRows([]); }} placeholder="例如 TS2026" /></Field>
                      <Field label="初始售价（分）"><input type="number" min="0" className={inputCls} value={matrixPrice}
                        onChange={(e) => { setMatrixPrice(e.target.value); setMatrixDraftRows([]); }} /></Field>
                      <Field label="初始库存"><input type="number" min="0" className={inputCls} value={matrixStock}
                        onChange={(e) => { setMatrixStock(e.target.value); setMatrixDraftRows([]); }} /></Field>
                      <Field label="安全库存"><input type="number" min="0" className={inputCls} value={matrixSafetyStock}
                        onChange={(e) => { setMatrixSafetyStock(e.target.value); setMatrixDraftRows([]); }} /></Field>
                      <div className="col-span-2 text-xs text-dim xl:col-span-3">
                        预计生成 <strong className="text-text">{matrixSize(matrixDimensions)}</strong> 个组合；售价填 0 时继承 SPU 售价 {fmtMoney(productPrice, productCurrency)}。
                      </div>
                      <div className="flex items-end justify-end"><Button onClick={buildMatrixPreview}>2 · 生成预览</Button></div>
                    </div>
                  </div>
                  {matrixInputErrors.length > 0 && <div className="mt-2 rounded-lg border border-err/25 bg-err/5 px-3 py-2 text-xs text-err" role="alert">{matrixInputErrors.join("；")}</div>}

                  {matrixDraftRows.length > 0 && <>
                    <div className="mt-4 flex flex-wrap items-end gap-2 border-t border-border pt-3">
                      <Field label="批量售价（分）"><input className={`${inputCls} w-32`} type="number" min="0" value={matrixBulkPrice} onChange={(e) => setMatrixBulkPrice(e.target.value)} /></Field>
                      <Button variant="ghost" onClick={() => applyMatrixBulk("price_cents", matrixBulkPrice)}>应用价格</Button>
                      <Field label="批量库存"><input className={`${inputCls} w-28`} type="number" min="0" value={matrixBulkStock} onChange={(e) => setMatrixBulkStock(e.target.value)} /></Field>
                      <Button variant="ghost" onClick={() => applyMatrixBulk("stock", matrixBulkStock)}>应用库存</Button>
                      <Button variant="ghost" onClick={() => setMatrixDraftRows((rows) => rows.map((row) => ({ ...row, active: true })))}>全部启用</Button>
                      <Button variant="ghost" onClick={() => setMatrixDraftRows((rows) => rows.map((row) => ({ ...row, active: false })))}>全部停用</Button>
                      <span className="ml-auto text-xs text-dim">阻断 {matrixBlockingIssues.length} · 提醒 {matrixWarnings}</span>
                    </div>
                    <div className="mt-2 max-h-72 overflow-auto rounded-lg border border-border bg-panel">
                      <table className="w-full min-w-[760px] text-xs">
                        <thead><tr className="sticky top-0 border-b border-border bg-panel text-left text-dim">
                          <th className="px-3 py-2">规格组合</th><th className="px-3 py-2">SKU 编码</th><th className="px-3 py-2">售价（分）</th><th className="px-3 py-2">库存</th><th className="px-3 py-2">安全库存</th><th className="px-3 py-2">商城</th><th className="px-3 py-2">操作</th>
                        </tr></thead>
                        <tbody>{matrixDraftRows.map((row) => (
                          <tr key={row.rowId} className="border-b border-border/60 last:border-0">
                            <td className="whitespace-nowrap px-3 py-2">{matrixDimensions.map((dimension) => `${dimension.name}: ${row.options[dimension.name]}`).join(" · ")}</td>
                            <td className="px-3 py-2"><input aria-label="SKU 编码" className={`${inputCls} min-w-40`} value={row.sku} onChange={(e) => patchMatrixRow(row.rowId, { sku: e.target.value.toUpperCase() })} /></td>
                            <td className="px-3 py-2"><input aria-label="售价" className={`${inputCls} w-24`} type="number" min="0" value={row.price_cents} onChange={(e) => patchMatrixRow(row.rowId, { price_cents: e.target.value })} /></td>
                            <td className="px-3 py-2"><input aria-label="库存" className={`${inputCls} w-20`} type="number" min="0" value={row.stock} onChange={(e) => patchMatrixRow(row.rowId, { stock: e.target.value })} /></td>
                            <td className="px-3 py-2"><input aria-label="安全库存" className={`${inputCls} w-20`} type="number" min="0" value={row.safety_stock} onChange={(e) => patchMatrixRow(row.rowId, { safety_stock: e.target.value })} /></td>
                            <td className="px-3 py-2"><input aria-label="商城启用" type="checkbox" checked={row.active} onChange={(e) => patchMatrixRow(row.rowId, { active: e.target.checked })} /></td>
                            <td className="px-3 py-2"><button className="text-err hover:underline" onClick={() => setMatrixDraftRows((rows) => rows.filter((candidate) => candidate.rowId !== row.rowId))}>移除</button></td>
                          </tr>
                        ))}</tbody>
                      </table>
                    </div>
                  </>}
                  {matrixError && <div role="alert" className="mt-3 rounded-lg border border-err/25 bg-err/5 p-3 text-sm text-err">{matrixError}<p className="mt-1 text-xs">草稿已保留。网络错误时请先核对刷新后的 SKU 列表，确认提交结果后再重试。</p></div>}
                  <div className="mt-3 flex flex-wrap items-center justify-end gap-2">
                    {matrixBlockingIssues.length > 0 && <span className="mr-auto text-xs text-err" role="alert">{matrixBlockingIssues[0]}</span>}
                    <Button variant="ghost" onClick={() => { setMatrixOpen(false); setMatrixDraftRows([]); }}>取消</Button>
                    <Button disabled={matrixDraftRows.length === 0 || matrixInputErrors.length > 0 || matrixBlockingIssues.length > 0 || createMatrix.isPending} onClick={() => createMatrix.mutate()}>
                      {createMatrix.isPending ? "提交中…" : `3 · 提交 ${matrixDraftRows.length} 个 SKU`}
                    </Button>
                  </div>
                </fieldset>
              )}

              <div className="mb-2 flex flex-wrap items-center gap-2">
                <input className={`${inputCls} max-w-xs`} value={skuKeyword} onChange={(e) => setSkuKeyword(e.target.value)} placeholder="搜索 SKU 或规格值…" />
                <select className={selectCls} value={skuStatus} onChange={(e) => setSkuStatus(e.target.value as typeof skuStatus)}>
                  <option value="all">全部 SKU</option><option value="ready">启用且资料完整</option><option value="attention">需要处理</option><option value="inactive">已停用</option>
                </select>
                <span className="text-xs text-dim">显示 {visibleVariants.length} / {detail.variants.length}</span>
              </div>
              <div className="max-h-96 overflow-auto rounded-lg border border-border">
                <table className="w-full min-w-[840px] text-sm">
                  <thead>
                    <tr className="sticky top-0 border-b border-border bg-panel text-left text-xs text-dim">
                      <th className="px-3 py-2">SKU</th><th className="px-3 py-2">规格</th>
                      <th className="px-3 py-2">价格</th><th className="px-3 py-2">库存 / 安全</th><th className="px-3 py-2">检查</th><th className="px-3 py-2">状态</th><th className="px-3 py-2">操作</th>
                    </tr>
                  </thead>
                  <tbody>
                    {visibleVariants.map(({ variant: v, readiness }) => (
                      <tr key={v.id} className="border-b border-border last:border-0">
                        <td className="px-3 py-2"><div className="flex items-center gap-2">{v.image_url && <img src={v.image_url} alt="" onError={() => setFailedImages(old => new Set(old).add(v.image_url))} className="h-10 w-10 shrink-0 rounded border border-border object-contain" />}<div><b>{v.sku}</b>{v.barcode && <p className="text-xs text-dim">{v.barcode}</p>}</div></div></td>
                        <td className="px-3 py-2 text-dim">{Object.entries(v.options).map(([k, val]) => `${k}:${val}`).join(" · ") || "—"}</td>
                        <td className="px-3 py-2">{v.price_cents ? fmtMoney(v.price_cents, productCurrency) : <span>随主档<small className="block text-dim">{fmtMoney(productPrice, productCurrency)}</small></span>}</td>
                        <td className="px-3 py-2"><span className={v.stock <= v.safety_stock ? "font-semibold text-err" : ""}>{v.stock} / {v.safety_stock}</span><p className="text-xs text-dim">{v.stock === 0 ? "缺货" : v.stock <= v.safety_stock ? "低库存" : "有货"} · 占用 {v.reserved_stock}</p></td>
                        <td className="px-3 py-2"><Badge tone={readiness.blocking.length ? "err" : readiness.warnings.length ? "warn" : "accent"}>{readiness.blocking.length ? `${readiness.blocking.length} 项阻断` : readiness.warnings.length ? `${readiness.warnings.length} 项提醒` : "完整"}</Badge><p className="mt-1 max-w-48 text-[11px] text-dim" title={[...readiness.blocking, ...readiness.warnings].join("；")}>{[...readiness.blocking, ...readiness.warnings].slice(0, 2).join("；")}</p></td>
                        <td className="px-3 py-2"><Badge tone={v.active ? "accent" : "neutral"}>{v.active ? "启用" : "停用"}</Badge></td>
                        <td className="px-3 py-2">
                          <span className="flex gap-1">
                            <Button variant="ghost" onClick={() => { setEditingVar(v); setVarForm({ barcode: v.barcode || "", sku: v.sku, options: { ...v.options }, price_cents: String(v.price_cents), stock: String(v.stock), safety_stock: String(v.safety_stock), weight_g: String(v.weight_g), image_url: v.image_url, active: v.active }); setShowVarForm(true); }}>编辑</Button>
                            <Button variant="ghost" onClick={() => { if (window.confirm(`确认删除 SKU ${v.sku}？有未完成订单引用时系统会拒绝。`)) delVariant.mutate(v.id); }}>删除</Button>
                          </span>
                        </td>
                      </tr>
                    ))}
                    {visibleVariants.length === 0 && (
                      <tr><td colSpan={7} className="px-3 py-6 text-center text-sm text-dim">{detail.variants.length === 0 ? `暂无 SKU${dims.length > 0 ? `，按维度 ${dims.join(" / ")} 添加` : ""}` : "没有符合筛选条件的 SKU"}</td></tr>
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
                    <Field label="条码 / GTIN"><input className={inputCls} maxLength={64} value={varForm.barcode} onChange={e => setVarForm({...varForm, barcode:e.target.value})} /></Field>
                    {dims.map((d) => (
                      <Field key={d} label={d}><input className={inputCls} value={varForm.options[d] ?? ""}
                        onChange={(e) => setVarForm({ ...varForm, options: { ...varForm.options, [d]: e.target.value } })} /></Field>
                    ))}
                    <Field label="价格（0=随主档）"><input type="number" min="0" className={inputCls} value={varForm.price_cents}
                      onChange={(e) => setVarForm({ ...varForm, price_cents: e.target.value })} /></Field>
                    <Field label={editingVar ? "库存（通过调整库存操作变更）" : "初始库存"}><input type="number" min="0" disabled={Boolean(editingVar)} className={inputCls} value={varForm.stock}
                      onChange={(e) => setVarForm({ ...varForm, stock: e.target.value })} /></Field>
                    <Field label="安全库存"><input type="number" min="0" className={inputCls} value={varForm.safety_stock}
                      onChange={(e) => setVarForm({ ...varForm, safety_stock: e.target.value })} /></Field>
                    <Field label="重量(g)"><input type="number" min="0" className={inputCls} value={varForm.weight_g}
                      onChange={(e) => setVarForm({ ...varForm, weight_g: e.target.value })} /></Field>
                    <label className="flex items-center gap-2 self-end pb-2 text-sm">
                      <input type="checkbox" checked={varForm.active}
                        onChange={(e) => setVarForm({ ...varForm, active: e.target.checked })} />
                      在商城启用此 SKU
                    </label>
                    <Field label="规格图 URL"><input className={inputCls} value={varForm.image_url}
                      onChange={(e) => setVarForm({ ...varForm, image_url: e.target.value })} placeholder="可选，或保存后上传" /></Field>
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
                  {variantFormIssues.length > 0 && <p className="mt-2 text-xs text-err" role="alert">{variantFormIssues.join("；")}</p>}
                  <div className="mt-3 flex justify-end gap-2">
                    <Button variant="ghost" disabled={uploading || saveVariant.isPending} onClick={() => { setVarForm(emptyVar); setEditingVar(null); setShowVarForm(false); }}>取消</Button>
                    <Button disabled={uploading || variantFormIssues.length > 0 || saveVariant.isPending} onClick={() => saveVariant.mutate({ ...varForm, sku: varForm.sku.trim(), price_cents: Number(varForm.price_cents), stock: Number(varForm.stock), safety_stock: Number(varForm.safety_stock), weight_g: Number(varForm.weight_g) })}>
                      {saveVariant.isPending ? "保存中…" : "保存 SKU"}
                    </Button>
                  </div>
                </div>
              )}
            </div>
          </div>
        )}
      </section>}

      {/* 调整库存弹窗：走原子库存系统，避免直写主档 stock */}
      <Modal open={adjustOpen} onClose={() => setAdjustOpen(false)} title={`调整库存 · ${detail?.product.name ?? ""}`} width="max-w-sm">
        <div className="space-y-3">
          {Boolean(detail?.variants.length) && <Field label="准确 SKU"><select className={selectCls} value={adjustForm.variant_id} onChange={e => setAdjustForm({ ...adjustForm, variant_id: e.target.value })}>
            <option value="">请选择要调整的规格</option>{detail?.variants.map(v => <option key={v.id} value={v.id}>{v.sku} · {Object.values(v.options).join(" / ")}</option>)}
          </select></Field>}
          <Field label="类型">
            <select className={selectCls} value={adjustForm.type} onChange={(e) => setAdjustForm({ ...adjustForm, type: e.target.value as "in" | "out" | "adjust" })}>
              <option value="in">入库 (+)</option>
              <option value="out">出库 (-)</option>
              <option value="adjust">盘点调整</option>
            </select>
          </Field>
          <p className="text-sm">{stockSnapshot.isError ? "库存快照加载失败，请关闭后重试" : stockSnapshot.data ? `当前实存 ${stockSnapshot.data.qty} · 占用 ${stockSnapshot.data.locked_qty} · 可用 ${stockSnapshot.data.available}` : "请选择 SKU 并等待库存加载"}</p>
          <Field label={adjustForm.type === "adjust" ? "盘点后实存总数（含占用，可为 0）" : "变动数量（>0）"}><input type="number" className={inputCls} value={adjustForm.qty}
            onChange={(e) => setAdjustForm({ ...adjustForm, qty: e.target.value })} /></Field>
          <Field label="原因"><input className={inputCls} value={adjustForm.reason}
            onChange={(e) => setAdjustForm({ ...adjustForm, reason: e.target.value })} placeholder="如 采购到货 / 盘点校正" /></Field>
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onClick={() => setAdjustOpen(false)}>取消</Button>
            <Button onClick={() => adjustStock.mutate()} disabled={adjustStock.isPending || !stockSnapshot.data || !Number.isSafeInteger(Number(adjustForm.qty)) || Number(adjustForm.qty) < (adjustForm.type === "adjust" ? stockSnapshot.data.locked_qty : 1) || (Boolean(detail?.variants.length) && !adjustForm.variant_id)}>确定</Button>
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
