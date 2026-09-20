import { useMemo, useRef, useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi, type TradeDocument, type TradeDocumentPreview, type TradeDocumentSourceType, type TradeDocumentType } from "../api";
import { Badge, Card, Field, Modal, PageHeader, Pagination, Table, fmtMoney, fmtTime, inputCls, selectCls, statusTone, useToast } from "../components/ui";

const DOCUMENT_TYPES: Array<{ value: TradeDocumentType; label: string; source: TradeDocumentSourceType | "both" }> = [
  { value: "commercial_invoice", label: "商业发票", source: "order" },
  { value: "packing_list", label: "装箱单", source: "order" },
  { value: "proforma_invoice", label: "形式发票", source: "order" },
  { value: "purchase_contract", label: "采购合同", source: "purchase_order" },
  { value: "sales_contract", label: "销售合同", source: "order" },
  { value: "customs_declaration", label: "报关单资料", source: "order" },
  { value: "certificate_of_origin", label: "原产地证明资料", source: "both" },
  { value: "shipping_instruction", label: "托运委托书", source: "order" },
  { value: "shipping_document", label: "提单或运单", source: "order" },
];

const typeLabel = (type: string) => DOCUMENT_TYPES.find((item) => item.value === type)?.label ?? type;
const sourceLabel = (type: string) => type === "purchase_order" ? "采购单" : "商城订单";
const statusLabel = (status: string) => ({ draft: "草稿", pending_external: "待外部签发", incomplete: "资料不全", ready: "可下载", generated: "已生成", issued: "外部已签发", voided: "已作废" }[status] ?? status);
const pretty = (value: unknown) => typeof value === "object" && value !== null ? JSON.stringify(value, null, 2) : String(value ?? "—");
const FIELD_LABELS: Record<string, string> = {
  "merchant.trade_name": "商家/出口方名称（店铺资料）",
  source_updated_at: "来源数据更新时间",
  source: "有效的商城订单或采购单",
  "order.order_no": "商城订单号",
  "order.currency": "订单币种",
  "order.total_cents": "订单金额",
  "order.address.name": "收件人姓名",
  "order.address.country": "两位国家代码",
  "order.address.city": "收件城市",
  "order.address.line1": "收件详细地址",
  "order.items": "订单商品明细",
  "purchase_order.po_no": "采购单号",
  "purchase_order.currency": "采购单币种",
  "purchase_order.total_cents": "采购单金额",
  "purchase_order.supplier.name": "供应商名称",
  "purchase_order.supplier.country": "供应商国家/地区",
  "purchase_order.supplier.payment_terms": "采购付款条款",
  "purchase_order.items": "采购商品明细",
  shipments: "承运商发货记录",
  "packaging.package_count": "真实包裹数量",
  "packaging.net_weight_g": "包裹商品净重",
};
const missingFieldLabel = (field: string) => {
  if (FIELD_LABELS[field]) return FIELD_LABELS[field];
  const line = field.match(/^(order|purchase_order)\.items\[(\d+)]\.(.+)$/);
  if (line) {
    const [, source, rawIndex, name] = line;
    const prefix = `${source === "order" ? "订单" : "采购"}商品第 ${Number(rawIndex) + 1} 项`;
    const suffix: Record<string, string> = {
      product_name: "商品名称", qty: "有效数量", unit_price_cents: "有效单价",
      unit_weight_g: "商品重量", country_of_origin: "原产国", hs_code: "HS 编码",
    };
    return `${prefix}：${suffix[name] ?? name}`;
  }
  const shipment = field.match(/^shipments\[(\d+)]\.(carrier|tracking_no)$/);
  if (shipment) return `第 ${Number(shipment[1]) + 1} 个包裹：${shipment[2] === "carrier" ? "承运商" : "真实运单号"}`;
  return field;
};
const downloadName = (contentDisposition: string | null, fallback: string) => {
  const encoded = contentDisposition?.match(/filename\*=UTF-8''([^;]+)/i)?.[1];
  if (encoded) {
    try { return decodeURIComponent(encoded); } catch { return fallback; }
  }
  return contentDisposition?.match(/filename="?([^";]+)"?/i)?.[1] || fallback;
};

export function TradeDocumentsPage() {
  const { api } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const [page, setPage] = useState(1);
  const [typeFilter, setTypeFilter] = useState("");
  const [statusFilter, setStatusFilter] = useState("");
  const [sourceType, setSourceType] = useState<TradeDocumentSourceType>("order");
  const [documentType, setDocumentType] = useState<TradeDocumentType>("commercial_invoice");
  const [sourceId, setSourceId] = useState("");
  const [preview, setPreview] = useState<TradeDocumentPreview | null>(null);
  const [detailId, setDetailId] = useState<string | null>(null);
  const idempotencyKey = useRef(crypto.randomUUID());
  const resetSubmission = () => { idempotencyKey.current = crypto.randomUUID(); setPreview(null); };

  const list = useQuery({
    queryKey: ["erp", "trade-documents", page, typeFilter, statusFilter],
    queryFn: () => erpApi(api).tradeDocuments({ limit: 20, offset: (page - 1) * 20, document_type: typeFilter || undefined, status: statusFilter || undefined }),
  });
  const detail = useQuery({
    queryKey: ["erp", "trade-document", detailId],
    queryFn: () => erpApi(api).tradeDocument(detailId!), enabled: !!detailId,
  });
  const previewMutation = useMutation({
    mutationFn: () => erpApi(api).previewTradeDocument({ document_type: documentType, source_type: sourceType, source_id: sourceId.trim() }),
    onSuccess: setPreview,
    onError: (error) => toast.err(error instanceof ApiClientError ? error.message : "单据预览失败"),
  });
  const createMutation = useMutation({
    mutationFn: () => erpApi(api).createTradeDocument({ document_type: documentType, source_type: sourceType, source_id: sourceId.trim(), idempotency_key: idempotencyKey.current }),
    onSuccess: (document) => {
      toast.ok(`已生成${document.status === "pending_external" ? "待外部签发单据" : "草稿"} ${document.document_no}`); resetSubmission(); setSourceId("");
      qc.invalidateQueries({ queryKey: ["erp", "trade-documents"] });
    },
    onError: (error) => toast.err(error instanceof ApiClientError ? error.message : "生成失败"),
  });
  const allowedTypes = useMemo(() => DOCUMENT_TYPES.filter((item) => item.source === "both" || item.source === sourceType), [sourceType]);
  const openDownload = async (id: string, print = false) => {
    const printWindow = print ? window.open("", "_blank") : null;
    if (print && !printWindow) { toast.err("浏览器已拦截打印窗口"); return; }
    try {
      const format = print ? "html" : "pdf";
      const result = await erpApi(api).tradeDocumentDownload(id, format);
      const url = URL.createObjectURL(result.blob);
      if (printWindow) {
        printWindow.location.href = url;
        printWindow.addEventListener("load", () => {
          printWindow.focus();
          printWindow.print();
          window.setTimeout(() => URL.revokeObjectURL(url), 60_000);
        }, { once: true });
      } else {
        const link = document.createElement("a");
        link.href = url;
        link.download = downloadName(result.contentDisposition, `trade-document-${id}.pdf`);
        document.body.appendChild(link); link.click(); link.remove();
        URL.revokeObjectURL(url);
      }
    } catch (error) {
      printWindow?.close();
      toast.err(error instanceof ApiClientError ? error.message : (print ? "打印版加载失败" : "单据下载失败"));
    }
  };

  return <div className="space-y-4">
    <PageHeader title="外贸单据" desc="由商城订单或采购单生成九类贸易单据；平台生成件不代表海关、商会或承运商已签发" />

    <Card title="生成单据" desc="先预览并补齐必填资料，再生成可审计草稿；页面不收集任何平台密钥">
      <div className="grid gap-3 md:grid-cols-4">
        <Field label="来源" className="mb-0"><select className={selectCls + " w-full"} value={sourceType} onChange={(e) => { const next = e.target.value as TradeDocumentSourceType; setSourceType(next); const first = DOCUMENT_TYPES.find((item) => item.source === "both" || item.source === next); if (first) setDocumentType(first.value); resetSubmission(); }}><option value="order">商城订单</option><option value="purchase_order">采购单</option></select></Field>
        <Field label="单据类型" className="mb-0"><select className={selectCls + " w-full"} value={documentType} onChange={(e) => { setDocumentType(e.target.value as TradeDocumentType); resetSubmission(); }}>{allowedTypes.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}</select></Field>
        <Field label="来源 ID" className="mb-0"><input className={inputCls} value={sourceId} maxLength={36} onChange={(e) => { setSourceId(e.target.value); resetSubmission(); }} placeholder="输入商城订单或采购单 ID" /></Field>
        <div className="flex items-end"><Button disabled={!sourceId.trim() || previewMutation.isPending} onClick={() => previewMutation.mutate()}>{previewMutation.isPending ? "检查中…" : "生成预览"}</Button></div>
      </div>
      {preview && <div className={`mt-4 rounded-lg border p-4 ${preview.ready ? "border-accent/30 bg-accent/5" : "border-err/40 bg-err/5"}`}>
        <div className="flex flex-wrap items-center justify-between gap-3"><div><div className="flex flex-wrap items-center gap-2"><p className="font-medium">{typeLabel(preview.document_type)} · {preview.source_id}</p><Badge tone={preview.ready ? "accent" : "err"}>{preview.ready ? "资料校验通过" : "资料不全"}</Badge></div><p className="mt-1 text-xs text-dim">{preview.ready ? "来源快照已校验，可生成不可变平台草稿" : "系统不会猜测或代填贸易数据；请修正权威来源后重新预览"}</p></div><Button disabled={!preview.ready || createMutation.isPending} onClick={() => createMutation.mutate()}>{createMutation.isPending ? "生成中…" : "确认生成"}</Button></div>
        {!preview.ready && <div role="alert" className="mt-3 rounded-lg border border-err/30 bg-surface p-3"><p className="text-sm font-medium text-err">还缺 {preview.missing_fields.length} 项必填资料</p><ul className="mt-2 list-disc space-y-1 pl-5 text-sm">{preview.missing_fields.map((field) => <li key={field}>{missingFieldLabel(field)}<span className="ml-2 font-mono text-xs text-dim">{field}</span></li>)}</ul><p className="mt-2 text-xs text-dim">请在店铺资料、商品、订单、采购或物流模块补齐；本页只读取真实来源快照。</p></div>}
        {(preview.warnings ?? []).map((warning) => <p key={warning} className="mt-2 text-xs text-yellow-600">{warning}</p>)}
      </div>}
    </Card>

    <Card title="九类单据" desc="商业发票、装箱单、形式发票、采购合同、销售合同、报关资料、原产地资料、托运委托书、提单或运单">
      <div className="mb-3 flex flex-wrap gap-2"><select className={selectCls} value={typeFilter} onChange={(e) => { setTypeFilter(e.target.value); setPage(1); }}><option value="">全部类型</option>{DOCUMENT_TYPES.map((item) => <option key={item.value} value={item.value}>{item.label}</option>)}</select><select className={selectCls} value={statusFilter} onChange={(e) => { setStatusFilter(e.target.value); setPage(1); }}><option value="">全部状态</option><option value="draft">草稿</option><option value="pending_external">待外部签发</option><option value="issued">外部已签发</option><option value="voided">已作废</option></select></div>
      <Table<TradeDocument> rowKey={(row) => row.id} loading={list.isLoading} error={list.isError ? "外贸单据加载失败" : null} onRetry={() => list.refetch()} rows={list.data?.items ?? []} empty="暂无外贸单据" cols={[
        { key: "no", label: "单据号", render: (row) => <button className="font-medium text-accent hover:underline" onClick={() => setDetailId(row.id)}>{row.document_no}</button> },
        { key: "type", label: "类型", render: (row) => typeLabel(row.document_type) },
        { key: "source", label: "来源", render: (row) => <span>{sourceLabel(row.source_type)} · {row.source_id.slice(0, 10)}</span> },
        { key: "amount", label: "金额", render: (row) => row.total_cents === undefined ? "—" : fmtMoney(row.total_cents, row.currency) },
        { key: "status", label: "状态", render: (row) => <div className="flex gap-1"><Badge tone={row.status === "pending_external" ? "warn" : statusTone(row.status)}>{statusLabel(row.status)}</Badge></div> },
        { key: "time", label: "创建时间", render: (row) => fmtTime(row.created_at) },
        { key: "op", label: "操作", action: true, render: (row) => <div className="flex gap-1"><Button variant="ghost" onClick={() => setDetailId(row.id)}>详情</Button><Button variant="ghost" disabled={["incomplete", "voided"].includes(row.status)} onClick={() => openDownload(row.id)}>下载</Button><Button variant="ghost" disabled={["incomplete", "voided"].includes(row.status)} onClick={() => openDownload(row.id, true)}>打印</Button></div> },
      ]} />
      <Pagination page={page} pageSize={list.data?.limit ?? 20} total={list.data?.total ?? 0} onPage={setPage} />
    </Card>

    <Modal open={!!detailId} onClose={() => setDetailId(null)} title={`单据详情 · ${detail.data?.document_no ?? ""}`} width="max-w-3xl">
      {detail.isLoading ? <p className="text-sm text-dim">加载中…</p> : detail.isError ? <p className="text-sm text-err">详情加载失败</p> : detail.data && <div className="space-y-4 text-sm">
        <div className="flex flex-wrap items-center gap-2"><Badge tone={statusTone(detail.data.status)}>{statusLabel(detail.data.status)}</Badge><span>{typeLabel(detail.data.document_type)}</span><span className="text-dim">版本 {detail.data.version}</span></div>
        {detail.data.missing_fields.length > 0 && <div role="alert" className="rounded-lg border border-err/30 bg-err/5 p-3"><p className="font-medium text-err">该历史快照缺少必填资料，下载和打印已停用</p><ul className="mt-2 list-disc space-y-1 pl-5 text-xs">{detail.data.missing_fields.map((field) => <li key={field}>{missingFieldLabel(field)}</li>)}</ul></div>}
        {["pending_external", "issued"].includes(detail.data.status) && <p className="rounded-lg bg-yellow-500/10 p-3 text-xs text-yellow-600">海关申报、原产地证明及承运单据只能由对应外部权威机构签发；本平台仅生成业务资料快照，不会自行标记已签发。</p>}
        <div className="grid gap-3 md:grid-cols-2">{Object.entries(detail.data.data).map(([key, value]) => <div key={key} className="rounded-lg bg-surface p-3"><p className="text-xs text-dim">{key}</p><pre className="mt-1 whitespace-pre-wrap break-words font-sans text-sm">{pretty(value)}</pre></div>)}</div>
        <div className="flex gap-2"><Button variant="ghost" disabled={["incomplete", "voided"].includes(detail.data.status)} onClick={() => openDownload(detail.data!.id)}>下载 PDF</Button><Button variant="ghost" disabled={["incomplete", "voided"].includes(detail.data.status)} onClick={() => openDownload(detail.data!.id, true)}>打开打印版</Button></div>
      </div>}
    </Modal>
  </div>;
}
