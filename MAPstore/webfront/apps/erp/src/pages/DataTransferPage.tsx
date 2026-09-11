import { useMemo, useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { ApiClientError, Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { Link } from "react-router-dom";
import { erpApi, type DataTransferBatchStatus, type DataTransferInputMode, type DataTransferPreview, type DataTransferPreviewRow, type DataTransferSource } from "../api";
import { Badge, Card, Field, PageHeader, Table, fmtMoney, fmtTime, inputCls, selectCls, statusTone, useToast } from "../components/ui";

const SOURCES: Array<[DataTransferSource, string]> = [["shopify", "Shopify"], ["amazon", "Amazon"], ["temu", "Temu"], ["tiktok", "TikTok Shop"], ["1688", "1688"], ["alibaba", "Alibaba.com"], ["csv", "CSV（通用）"]];
const SAMPLE = JSON.stringify([{ external_id: "your-product-id", name: "Your product", price_cents: 1200, currency: "USD", variants: [], images: [] }], null, 2);

function csvRows(text: string): Record<string, unknown>[] {
  const records: string[][] = []; let row: string[] = []; let cell = ""; let quoted = false;
  for (let i = 0; i < text.length; i += 1) { const ch = text[i];
    if (quoted) { if (ch === '"' && text[i + 1] === '"') { cell += '"'; i += 1; } else if (ch === '"') quoted = false; else cell += ch; }
    else if (ch === '"') quoted = true; else if (ch === ",") { row.push(cell); cell = ""; }
    else if (ch === "\n" || ch === "\r") { if (ch === "\r" && text[i + 1] === "\n") i += 1; row.push(cell); records.push(row); row = []; cell = ""; } else cell += ch;
  }
  if (quoted) throw new Error("CSV 引号未闭合，请检查内容后重试");
  if (cell || row.length) { row.push(cell); records.push(row); }
  const nonEmpty = records.filter((r) => r.some((v) => v.trim() !== ""));
  if (nonEmpty.length < 2) throw new Error("CSV 至少需要表头和一行商品数据");
  const headers = nonEmpty[0].map((v) => v.trim());
  if (headers.some((h) => !h)) throw new Error("CSV 表头不能有空列名");
  if (new Set(headers).size !== headers.length) throw new Error("CSV 表头不能重复");
  return nonEmpty.slice(1).map((values, idx) => { if (values.length > headers.length) throw new Error(`CSV 第 ${idx + 2} 行列数多于表头`); return Object.fromEntries(headers.map((h, i) => [h, values[i] ?? ""])); });
}

function payloadRows(text: string, format: "json" | "csv"): Record<string, unknown>[] {
  if (!text.trim()) throw new Error("请粘贴商品 JSON 或 CSV");
  if (format === "csv") return csvRows(text);
  let parsed: unknown; try { parsed = JSON.parse(text); } catch { throw new Error("JSON 格式无效，请修正后重试"); }
  const rows = Array.isArray(parsed) ? parsed : (parsed && typeof parsed === "object" && Array.isArray((parsed as { rows?: unknown }).rows) ? (parsed as { rows: unknown[] }).rows : null);
  if (!rows || rows.length === 0 || rows.some((r) => !r || typeof r !== "object" || Array.isArray(r))) throw new Error("JSON 必须是商品对象数组，或包含 rows 数组的对象");
  return rows as Array<Record<string, unknown>>;
}
function rowNumber(row: DataTransferPreviewRow, index: number) { return row.row_number ?? row.row ?? index + 1; }
function rowName(row: DataTransferPreviewRow) { return row.name ?? row.title ?? "—"; }
function rowPrice(row: DataTransferPreviewRow) { const cents = typeof row.price_cents === "number" ? row.price_cents : row.price_cents == null || row.price_cents === "" ? null : Number(row.price_cents); if (cents != null && Number.isFinite(cents)) return fmtMoney(cents, row.currency || "USD"); return row.price == null || row.price === "" ? "—" : `${row.price} ${row.currency ?? ""}`.trim(); }
function rowPlan(row: DataTransferPreviewRow) { const action = String(row.planned_action ?? row.action ?? row.status ?? "—").toLowerCase(); if (["pending", "created", "create"].includes(action)) return "created"; if (["updated", "update"].includes(action)) return "updated"; if (["skipped", "skip", "conflict", "invalid", "failed"].includes(action)) return "skip"; return action; }
function rowErrors(row: DataTransferPreviewRow) { return row.errors ?? (row.error ? [row.error] : []); }
function errorText(error: unknown, fallback: string) { return error instanceof ApiClientError ? error.message : error instanceof Error ? error.message : fallback; }

export function DataTransferPage() {
  const { api } = useAuth(); const toast = useToast();
  const [shopId, setShopId] = useState(""); const [siteId, setSiteId] = useState("");
  const [source, setSource] = useState<DataTransferSource>("shopify"); const [mode, setMode] = useState<DataTransferInputMode>("connector"); const [format, setFormat] = useState<"json" | "csv">("json");
  const [connectionId, setConnectionId] = useState(""); const [importText, setImportText] = useState(""); const [parseError, setParseError] = useState(""); const [preview, setPreview] = useState<DataTransferPreview | null>(null); const [batchId, setBatchId] = useState(""); const [submittedRows, setSubmittedRows] = useState<Array<Record<string, unknown>>>([]); const [applyOperationKey, setApplyOperationKey] = useState(() => crypto.randomUUID());
  const channelsQ = useQuery({ queryKey: ["erp", "channels"], queryFn: () => erpApi(api).channelConnections() });
  const sourceConnections = (channelsQ.data?.connections ?? []).filter((c) => c.channel === source);
  // Connector imports must start from a verified channel.  A saved credential
  // or a platform implementation being installed does not prove the tenant
  // can retrieve provider data.
  const connections = sourceConnections.filter((c) => c.status === "connected" && c.sync_enabled);
  const blockedConnection = sourceConnections.find((c) => !(c.status === "connected" && c.sync_enabled));
  const effectiveConnectionId = connectionId || connections[0]?.channel || "";
  const previewImport = useMutation({ mutationFn: (rows: Array<Record<string, unknown>>) => erpApi(api).importPreview({ shop_id: shopId.trim() || undefined, source, rows, update_existing: false, operation_key: crypto.randomUUID() }), onSuccess: (result) => { setPreview(result); setBatchId(""); result.ok === false || result.can_apply === false ? toast.err("预览未通过，请处理错误后重试") : toast.ok(`预览完成：${result.total_rows ?? result.rows?.length ?? 0} 行`); }, onError: (error) => toast.err(errorText(error, "预览失败，未创建任何商品")) });
  const applyImport = useMutation({ mutationFn: () => { if (!preview?.batch_id || !preview.preview_token) throw new Error("预览批次已失效，请重新预览"); return erpApi(api).importApply({ batch_id: preview.batch_id, preview_token: preview.preview_token, input_digest: preview.input_digest, operation_key: applyOperationKey }); }, onSuccess: (result) => { setBatchId(result.batch_id); toast.ok(`已提交导入批次 ${result.batch_id.slice(0, 8)}…，商品保持下架草稿`); }, onError: (error) => toast.err(errorText(error, "应用失败，未确认导入结果")) });
  const statusQ = useQuery({ queryKey: ["erp", "import-status", batchId], queryFn: () => erpApi(api).importStatus(batchId), enabled: !!batchId, refetchInterval: batchId ? 3000 : false });
  const exportData = useMutation({ mutationFn: () => erpApi(api).exportData({ entity_type: "products", shop_id: shopId.trim(), format: "json", version: "v1" }), onSuccess: (result) => toast.ok(`导出任务已创建：${String(result.job_id ?? "").slice(0, 8)}…`), onError: (error) => toast.err(errorText(error, "导出失败")) });
  const previewRows = (preview?.rows ?? []).map((row) => { const externalId = row.external_id; const original = submittedRows.find((item) => String(item.external_id ?? item.external_product_id ?? item.id ?? "") === String(externalId ?? "")); return original ? { ...original, ...row } as DataTransferPreviewRow : row; }); const previewCounts = preview?.counts ?? {};
  const canApply = !!preview && preview.ok !== false && preview.can_apply !== false && !!preview.batch_id && !!preview.preview_token && previewRows.length > 0 && !applyImport.isPending;
  const parsedSummary = useMemo(() => { if (mode !== "payload" || !importText.trim()) return ""; try { return `${payloadRows(importText, source === "csv" ? "csv" : format).length} 行待预览`; } catch { return ""; } }, [format, importText, mode, source]);
  const onPreview = () => { setParseError(""); setPreview(null); setApplyOperationKey(crypto.randomUUID()); if (mode === "connector" && !effectiveConnectionId) { setParseError("该平台没有已配置的连接器，请先在渠道配置完成连接"); return; } try { const rows = mode === "payload" ? payloadRows(importText, source === "csv" ? "csv" : format) : []; setSubmittedRows(rows); previewImport.mutate(rows); } catch (error) { setParseError(errorText(error, "输入格式无效，请修正后重试")); } };
  const onApply = () => { if (!canApply || !preview) return; const invalid = preview.invalid ?? preview.invalid_rows ?? preview.conflicts ?? previewRows.filter((row) => rowErrors(row).length > 0 || row.status === "invalid" || row.status === "conflict").length; const detail = invalid > 0 ? `其中 ${invalid} 行有错误，仅应用可处理行` : ""; if (window.confirm(`确认应用本次预览？${detail}\n所有商品将以“下架草稿”创建或更新，库存不会从平台导入。`)) applyImport.mutate(); };
  const batch: DataTransferBatchStatus | undefined = statusQ.data ?? (batchId && applyImport.data ? applyImport.data : undefined);
  return <div className="space-y-4">
    <PageHeader title="跨平台商品导入" desc="从已配置的平台连接器或 JSON/CSV 载荷导入商品；先预览，确认后才应用。" />
    <Card title="导入来源" desc="连接器凭据只在渠道配置中管理，本页不会展示或收集任何平台 secret。">
      <div className="grid gap-3 md:grid-cols-3">
        <Field label="来源平台 *"><select className={selectCls} value={source} onChange={(e) => { const next = e.target.value as DataTransferSource; setSource(next); setPreview(null); setConnectionId(""); if (next === "csv") { setMode("payload"); setFormat("csv"); } }}>{SOURCES.map(([value, label]) => <option key={value} value={value}>{label}</option>)}</select></Field>
        <Field label="导入方式 *"><div className="flex h-[38px] items-center gap-3 text-sm"><label className="flex items-center gap-1.5"><input type="radio" checked={mode === "connector"} onChange={() => { setMode("connector"); setPreview(null); }} />已配置连接器拉取</label><label className="flex items-center gap-1.5"><input type="radio" checked={mode === "payload"} onChange={() => { setMode("payload"); setPreview(null); }} />粘贴 JSON/CSV</label></div></Field>
        {mode === "connector" ? <Field label="连接器 *"><select className={`${selectCls} w-full`} value={effectiveConnectionId} onChange={(e) => setConnectionId(e.target.value)}><option value="">选择已验证连接器…</option>{connections.map((c) => <option key={c.channel} value={c.channel}>{c.display_name || c.channel} · {c.provider || "默认连接器"} · 已验证</option>)}</select>{connections.length === 0 && <p className="mt-1 text-xs text-warn">{blockedConnection ? `${blockedConnection.display_name || source}：${blockedConnection.status_reason || "未完成连接验证"}` : "未找到该平台的已验证连接，请先到渠道与分发完成配置和同步验证。"}</p>}</Field> : <Field label="载荷格式"><select className={selectCls} value={source === "csv" ? "csv" : format} disabled={source === "csv"} onChange={(e) => setFormat(e.target.value as "json" | "csv")}><option value="json">JSON</option><option value="csv">CSV</option></select></Field>}
      </div>
      {channelsQ.isError && <div className="mt-3 flex items-center justify-between rounded-lg border border-err/30 bg-err/5 px-3 py-2 text-xs text-err" role="alert"><span>渠道连接读取失败，无法安全发起连接器导入。</span><Button variant="ghost" onClick={() => channelsQ.refetch()}>重试</Button></div>}
      {mode === "payload" && <><textarea className={`${inputCls} mt-1 min-h-[190px] font-mono text-xs`} value={importText} onChange={(e) => { setImportText(e.target.value); setParseError(""); setPreview(null); }} placeholder={source === "csv" || format === "csv" ? "粘贴 CSV：第一行为表头，至少包含 external_id、name…" : `粘贴商品 JSON 数组，例如：\n${SAMPLE}`} aria-label="商品导入 JSON 或 CSV" /><div className="mt-1 flex items-center justify-between text-xs text-dim"><span>{parsedSummary || "输入不会在本地写入商品，点击预览后才请求服务端。"}</span><span>建议单批不超过 500 行</span></div></>}
      {parseError && <div className="mt-3 rounded-lg border border-err/30 bg-err/5 px-3 py-2 text-sm text-err" role="alert">{parseError}</div>}
      <div className="mt-4 flex flex-wrap items-center gap-2"><Button disabled={previewImport.isPending || (mode === "connector" && !effectiveConnectionId)} onClick={onPreview}>{previewImport.isPending ? "预览中…" : "预览导入"}</Button><span className="text-xs text-dim">不会直接创建商品</span></div>
    </Card>
    {preview && <Card title="预览结果" desc="以下是服务端标准化后的结果。计划仅供确认，商品必须经过应用后才会创建。">
      <div className="mb-3 flex flex-wrap items-center gap-2 text-sm"><Badge tone={preview.ok !== false ? "accent" : "err"}>{preview.ok !== false ? "预览成功" : "预览失败"}</Badge><span>批次 {preview.batch_id?.slice(0, 8) ?? "—"}</span><span>共 {preview.total_rows ?? previewRows.length} 行</span><span>有效 {preview.valid_rows ?? previewRows.filter((r) => r.status !== "invalid" && r.status !== "conflict" && rowErrors(r).length === 0).length}</span><span className="text-err">错误 {preview.invalid ?? preview.invalid_rows ?? preview.conflicts ?? previewRows.filter((r) => r.status === "invalid" || r.status === "conflict" || rowErrors(r).length > 0).length}</span><span className="text-dim">创建 {previewCounts.created ?? preview.created ?? previewRows.filter((r) => ["pending", "created", "create"].includes(String(r.status ?? r.planned_action ?? "").toLowerCase())).length} · 更新 {previewCounts.updated ?? preview.updated ?? previewRows.filter((r) => ["updated", "update"].includes(String(r.status ?? r.planned_action ?? "").toLowerCase())).length} · 跳过 {previewCounts.skipped ?? preview.skipped ?? preview.conflicts ?? previewRows.filter((r) => ["invalid", "conflict", "skip", "skipped"].includes(String(r.status ?? r.planned_action ?? "").toLowerCase())).length}</span></div>
      {preview.warnings?.length ? <div className="mb-3 rounded-lg bg-yellow-500/10 px-3 py-2 text-xs text-yellow-700">{preview.warnings.map((warning, i) => <div key={`${warning}-${i}`}>⚠ {warning}</div>)}</div> : null}
      <Table<DataTransferPreviewRow> rowKey={(row, i) => `${row.external_id ?? "row"}-${rowNumber(row, i)}`} rows={previewRows} empty="服务端没有返回可预览行" cols={[{ key: "row", label: "行", render: (row, i) => rowNumber(row, i) }, { key: "external", label: "来源 ID", render: (row) => <span className="font-mono text-xs">{row.external_id || "—"}</span> }, { key: "name", label: "名称", render: (row) => <span className="max-w-[210px] truncate">{rowName(row)}</span> }, { key: "price", label: "价格/币种", render: (row) => <span className="whitespace-nowrap">{rowPrice(row)}<small className="ml-1 text-dim">{row.currency ?? ""}</small></span> }, { key: "specs", label: "规格", render: (row) => row.spec_count ?? row.variant_count ?? row.variants?.length ?? 0 }, { key: "images", label: "图片", render: (row) => row.image_count ?? row.images?.length ?? 0 }, { key: "plan", label: "计划", render: (row) => <Badge tone={rowPlan(row) === "skip" ? "neutral" : rowPlan(row) === "updated" ? "warn" : "accent"}>{rowPlan(row)}</Badge> }, { key: "issues", label: "警告/错误", render: (row) => <div className="max-w-[240px] text-xs">{(row.warnings ?? []).map((warning, i) => <div key={`w-${i}`} className="text-yellow-700">⚠ {warning}</div>)}{rowErrors(row).map((error, i) => <div key={`e-${i}`} className="text-err">✕ {error}</div>)}{(row.warnings ?? []).length === 0 && rowErrors(row).length === 0 && <span className="text-dim">—</span>}</div> }]} />
      {preview.errors?.length ? <div className="mt-3 rounded-lg border border-err/30 bg-err/5 px-3 py-2 text-xs text-err">{preview.errors.map((error, i) => <div key={`${error}-${i}`}>{error}</div>)}</div> : null}
      <div className="mt-4 flex flex-wrap items-center justify-between gap-3 rounded-lg bg-surface px-3 py-3"><p className="text-xs text-dim">所有商品都会以“下架草稿”创建/更新；平台库存不会自动成为商城库存，请在库存管理中另行核对。</p><Button disabled={!canApply} onClick={onApply}>{applyImport.isPending ? "应用中…" : "确认并应用预览"}</Button></div>
    </Card>}
    {batch && <Card title="导入批次" desc="批次状态来自服务端，失败行可在此核对。">{statusQ.isError && <div className="mb-3 flex items-center justify-between rounded-lg border border-err/30 bg-err/5 px-3 py-2 text-xs text-err" role="alert"><span>批次状态读取失败，当前仅显示最近一次服务端响应。</span><Button variant="ghost" onClick={() => statusQ.refetch()}>重试</Button></div>}<div className="mb-3 flex flex-wrap items-center gap-2 text-sm"><span className="font-mono text-xs">{batch.batch_id}</span><Badge tone={statusTone(batch.status)}>{batch.status}</Badge><span>共 {batch.total_rows ?? "—"} 行</span><span className="text-ok">成功 {batch.succeeded_rows ?? batch.succeeded ?? "—"}</span><span className="text-err">失败 {batch.failed_rows ?? batch.failed ?? "—"}</span>{batch.updated_at && <span className="text-dim">更新于 {fmtTime(batch.updated_at)}</span>}</div>{(batch.error_report ?? batch.errors ?? []).length ? <div className="max-h-48 overflow-y-auto rounded-lg border border-err/30 bg-err/5 px-3 py-2 text-xs text-err">{(batch.error_report ?? batch.errors ?? []).map((item, i) => <div key={`${item.row ?? item.row_number ?? i}-${item.external_id ?? ""}`}>第 {item.row_number ?? item.row ?? "—"} 行 {item.external_id ? `(${item.external_id}) ` : ""}{item.errors?.join("；") ?? item.error ?? "导入失败"}</div>)}</div> : <p className="text-xs text-dim">当前批次没有逐行错误。</p>}{(batch.status === "succeeded" || batch.status === "partial") && <div className="mt-4 flex flex-wrap gap-3"><Link className="text-sm text-accent hover:underline" to="/stock?tab=products">前往商品管理核对草稿 →</Link><Link className="text-sm text-accent hover:underline" to="/sourcing?tab=listing">前往刊登上货 →</Link></div>}</Card>}
    <Card title="店铺与站点（兼容入口）" desc="站点绑定与商品导入相互独立，导入商品不会改变默认站点。"><div className="grid gap-3 md:grid-cols-2"><input className={inputCls} value={shopId} onChange={(e) => setShopId(e.target.value)} placeholder="店铺 ID（可选）" /><input className={inputCls} value={siteId} onChange={(e) => setSiteId(e.target.value)} placeholder="站点 ID" /></div><div className="mt-3 flex flex-wrap gap-2"><BindSiteButton api={api} shopId={shopId} siteId={siteId} toast={toast} /><Button variant="ghost" disabled={exportData.isPending} onClick={() => exportData.mutate()}>{exportData.isPending ? "创建导出任务…" : "导出商品 JSON"}</Button></div></Card>
  </div>;
}

function BindSiteButton({ api, shopId, siteId, toast }: { api: ReturnType<typeof useAuth>["api"]; shopId: string; siteId: string; toast: ReturnType<typeof useToast> }) {
  const bindSite = useMutation({ mutationFn: () => erpApi(api).bindSite({ shop_id: shopId, site_id: siteId, is_default: true }), onSuccess: () => toast.ok("站点绑定已保存"), onError: (error) => toast.err(errorText(error, "绑定失败")) });
  return <Button className="mt-3" disabled={!shopId || !siteId || bindSite.isPending} onClick={() => bindSite.mutate()}>{bindSite.isPending ? "保存中…" : "绑定默认站点"}</Button>;
}
