import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi, type POrder, type PurchaseReconciliation, type PurchaseSuggestion, type ReplenishmentPlan, type SupplierFollowUpTask, type SupplierPerformance } from "../api";
import { Badge, Card, Modal, PageHeader, Pagination, Table, fmtMoney, fmtTime, statusTone, useToast } from "../components/ui";
import { trackEvent } from "../lib/analytics";

const isOverdue = (o: POrder) =>
  ["issued", "partial"].includes(o.status) &&
  !!o.expected_at && new Date(o.expected_at).getTime() < Date.now();

const ISO_CURRENCY_RE = /^[A-Z]{3}$/;

/** Preserve unknown legacy currency as unknown instead of presenting USD. */
const fmtPurchaseMoney = (cents: number, currency: string | null | undefined) =>
  currency ? fmtMoney(cents, currency) : `币种未设置 · ${(cents / 100).toFixed(2)}`;

export function PurchasePage() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [poItems, setPoItems] = useState<Record<string, number>>({});
  const [poCurrency, setPoCurrency] = useState("");
  const [receiveQty, setReceiveQty] = useState<Record<string, number>>({});
  const [receiveQuality, setReceiveQuality] = useState<Record<string, "accepted" | "rejected">>({});
  const [receiveLot, setReceiveLot] = useState<Record<string, string>>({});
  const [receiveSerials, setReceiveSerials] = useState<Record<string, string>>({});
  const [invoiceNo, setInvoiceNo] = useState("");
  const [invoiceAmount, setInvoiceAmount] = useState("");
  const [shipmentCarrier, setShipmentCarrier] = useState("");
  const [shipmentTrackingNo, setShipmentTrackingNo] = useState("");
  const [returnQty, setReturnQty] = useState<Record<string, number>>({});
  const [returnReason, setReturnReason] = useState("");
  const [detailId, setDetailId] = useState<string | null>(null);
  const [poPage, setPoPage] = useState(1);

  const { data: sug, isLoading: sugLoading } = useQuery({ queryKey: ["erp", "suggestions"], queryFn: () => erpApi(api).suggestions() });
  const { data: plans } = useQuery({ queryKey: ["erp", "replenishment-plans"], queryFn: () => erpApi(api).replenishmentPlans() });
  const { data: pos, isLoading: posLoading } = useQuery({ queryKey: ["erp", "pos", poPage], queryFn: () => erpApi(api).purchaseOrders({ page: poPage, page_size: 20 }) });
  const { data: performance } = useQuery({ queryKey: ["erp", "supplier-performance"], queryFn: () => erpApi(api).supplierPerformance() });
  const { data: followUps } = useQuery({ queryKey: ["erp", "supplier-follow-ups"], queryFn: () => erpApi(api).supplierFollowUps() });
  const { data: reconciliations } = useQuery({ queryKey: ["erp", "purchase-reconciliations"], queryFn: () => erpApi(api).purchaseReconciliations() });
  const { data: detail, isLoading: detailLoading } = useQuery({
    queryKey: ["erp", "po", detailId],
    queryFn: () => erpApi(api).purchaseOrderDetail(detailId!),
    enabled: !!detailId,
  });

  const invalidate = () => qc.invalidateQueries({ queryKey: ["erp"] });
  const createPO = useMutation({
    mutationFn: (input: { items: Record<string, number>; currency: string }) =>
      erpApi(api).createPurchaseOrder({
        currency: input.currency,
        items: Object.entries(input.items)
          .filter(([, qty]) => (qty || 0) > 0)
          .map(([key, qty]) => {
            const [product_id, variant_id = ""] = key.split("#");
            return { product_id, variant_id, qty };
          }),
      }),
    onSuccess: () => { invalidate(); toast.ok("采购单已创建"); setPoItems({}); setPoCurrency(""); trackEvent(api, "purchase"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "创建失败"),
  });
  const receive = useMutation({
    mutationFn: (input: { id: string; items?: Array<{ item_id: string; qty: number }> }) =>
      erpApi(api).receivePurchase(input.id, input.items ? { items: input.items } : {}),
    onSuccess: (r) => { invalidate(); setReceiveQty({}); setReceiveQuality({}); setReceiveLot({}); setReceiveSerials({}); toast.ok(`已收货入库（${r.status}）`); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "收货失败"),
  });
  const issue = useMutation({
    mutationFn: (id: string) => erpApi(api).issuePurchase(id),
    onSuccess: () => { invalidate(); toast.ok("采购单已下发供应商"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "下发失败"),
  });
  const confirm = useMutation({
    mutationFn: (id: string) => erpApi(api).confirmPurchase(id),
    onSuccess: () => { invalidate(); toast.ok("供应商已确认采购单"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "确认失败"),
  });
  const cancel = useMutation({
    mutationFn: (id: string) => erpApi(api).cancelPurchase(id),
    onSuccess: () => { invalidate(); toast.ok("采购单已取消"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "取消失败"),
  });
  const reconcile = useMutation({
    mutationFn: (input: { poId: string; invoiceNo: string; amount: number; currency: string | null }) =>
      erpApi(api).reconcilePurchase(input.poId, {
        invoice_no: input.invoiceNo,
        invoice_amount_cents: input.amount,
        ...(input.currency ? { currency: input.currency } : {}),
      }),
    onSuccess: (r) => { invalidate(); setInvoiceNo(""); setInvoiceAmount(""); toast.ok(r.status === "matched" ? "发票已匹配" : `发票存在差异（${r.variance_cents} 分）`); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "对账失败"),
  });
  const approveReconciliation = useMutation({
    mutationFn: (input: { id: string; acceptVariance?: boolean }) =>
      erpApi(api).approvePurchaseReconciliation(input.id, input.acceptVariance),
    onSuccess: () => { invalidate(); toast.ok("对账已审批"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "审批失败"),
  });
  const payReconciliation = useMutation({
    mutationFn: (id: string) => erpApi(api).payPurchaseReconciliation(id),
    onSuccess: () => { invalidate(); toast.ok("采购发票已登记付款"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "付款登记失败"),
  });
  const pollShipment = useMutation({
    mutationFn: (id: string) => erpApi(api).pollPurchaseShipment(id),
    onSuccess: (r) => { invalidate(); toast.ok(r.tracking_status ? `轨迹已更新：${r.tracking_status}` : "轨迹暂不可用"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "轨迹更新失败"),
  });
  const createShipment = useMutation({
    mutationFn: (input: { poId: string; carrier: string; trackingNo: string }) =>
      erpApi(api).createPurchaseShipment(input.poId, {
        carrier: input.carrier, tracking_no: input.trackingNo,
      }),
    onSuccess: () => { invalidate(); setShipmentCarrier(""); setShipmentTrackingNo(""); toast.ok("供应商发货已登记"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "发货登记失败"),
  });
  const returnPurchase = useMutation({
    mutationFn: (input: { poId: string; reason: string; items: Array<{ item_id: string; qty: number }> }) =>
      erpApi(api).returnPurchase(input.poId, { reason: input.reason, items: input.items }),
    onSuccess: () => { invalidate(); setReturnQty({}); setReturnReason(""); toast.ok("采购退供已完成"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "退供失败"),
  });
  const retryFollowUp = useMutation({
    mutationFn: (id: string) => erpApi(api).retrySupplierFollowUp(id),
    onSuccess: () => { invalidate(); toast.ok("跟进任务已重新排队"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "重试失败"),
  });
  const generatePlans = useMutation({
    mutationFn: () => erpApi(api).generatePlans(),
    onSuccess: (r) => { invalidate(); toast.ok(`已生成 ${r.created} 条补货计划`); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "计划生成失败"),
  });
  const approvePlan = useMutation({
    mutationFn: (id: string) => erpApi(api).approvePlan(id),
    onSuccess: () => { invalidate(); toast.ok("补货计划已审批"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "审批失败"),
  });
  const orderPlan = useMutation({
    mutationFn: (id: string) => erpApi(api).orderPlan(id, {}),
    onSuccess: () => { invalidate(); toast.ok("已由补货计划生成采购单"); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "生成采购单失败"),
  });

  const suggestions = sug?.suggestions ?? [];
  const orders = pos?.orders ?? [];
  const pickTotal = Object.values(poItems).reduce((a, b) => a + (b || 0), 0);
  const keyOf = (s: PurchaseSuggestion) => `${s.product_id}#${s.variant_id ?? ""}`;
  const urgencyTone = (u?: string): "err" | "warn" | "accent" =>
    u === "urgent" ? "err" : u === "soon" ? "warn" : "accent";

  return (
    <div className="space-y-4">
      <PageHeader title="采购管理" desc="服务端再订货规则 → 采购单 → 收货入库联动库存" />

      <Card title="供应商绩效" desc="基于实际收货记录评估交付稳定性">
        <Table<SupplierPerformance>
          rowKey={(s) => s.supplier_id}
          cols={[
            { key: "supplier", label: "供应商", render: (s) => <span className="font-medium">{s.supplier_name || "未命名供应商"}</span> },
            { key: "orders", label: "订单", render: (s) => s.orders },
            { key: "on_time", label: "准时率", render: (s) => <span className={s.on_time_rate < 0.8 ? "text-err" : "text-accent"}>{(s.on_time_rate * 100).toFixed(1)}%</span> },
            { key: "lead", label: "平均交期", render: (s) => `${s.avg_lead_time_days.toFixed(1)} 天` },
            { key: "overdue", label: "当前逾期", render: (s) => s.overdue ? <Badge tone="err">{s.overdue}</Badge> : "0" },
          ]}
          rows={performance?.suppliers ?? []}
          empty="暂无供应商履约数据"
        />
      </Card>

      <Card title="供应商跟进队列" desc="审批后的催交任务会等待对应连接器发送">
        <Table<SupplierFollowUpTask>
          rowKey={(task) => task.id}
          cols={[
            { key: "po", label: "采购单", render: (task) => task.purchase_order_id.slice(0, 8) },
            { key: "provider", label: "渠道", render: (task) => task.provider },
            { key: "status", label: "状态", render: (task) => <Badge tone={statusTone(task.status)}>{task.status}</Badge> },
            { key: "attempts", label: "尝试", render: (task) => `${task.attempts}/${task.max_attempts}` },
            { key: "error", label: "错误", render: (task) => task.last_error || "—" },
            { key: "op", label: "操作", render: (task) => ["failed", "awaiting_connector"].includes(task.status) ? <Button variant="ghost" onClick={() => retryFollowUp.mutate(task.id)}>重试</Button> : null },
          ]}
          rows={followUps?.tasks ?? []}
          empty="暂无供应商跟进任务"
        />
      </Card>

      <Card title="采购对账" desc="采购订单金额与供应商发票金额匹配">
        <Table<PurchaseReconciliation>
          rowKey={(row) => row.id}
          cols={[
            { key: "invoice", label: "发票号", render: (row) => row.invoice_no },
            { key: "po", label: "采购单", render: (row) => row.purchase_order_id.slice(0, 8) },
            { key: "amount", label: "订单 / 发票", render: (row) => `${fmtMoney(row.order_amount_cents, row.currency)} / ${fmtMoney(row.invoice_amount_cents, row.currency)}` },
            { key: "status", label: "状态", render: (row) => <Badge tone={row.status === "matched" ? "accent" : "err"}>{row.status}</Badge> },
            { key: "variance", label: "差异", render: (row) => row.variance_cents ? fmtMoney(row.variance_cents, row.currency) : "—" },
            { key: "due", label: "到期日", render: (row) => row.due_at ? fmtTime(row.due_at) : "—" },
            { key: "op", label: "操作", render: (row) => <div className="flex gap-2">
              {row.status === "matched" && row.purchase_order_status === "received" && <Button variant="ghost" onClick={() => approveReconciliation.mutate({ id: row.id })}>审批</Button>}
              {row.status === "variance" && row.purchase_order_status === "received" && <Button variant="ghost" onClick={() => approveReconciliation.mutate({ id: row.id, acceptVariance: true })}>接受差异</Button>}
              {row.status !== "approved" && ["matched", "variance"].includes(row.status) && row.purchase_order_status !== "received" && <span className="text-xs text-dim">待收货</span>}
              {row.status === "approved" && <Button variant="ghost" onClick={() => payReconciliation.mutate(row.id)}>付款</Button>}
            </div> },
          ]}
          rows={reconciliations?.reconciliations ?? []}
          empty="暂无采购发票对账记录"
        />
      </Card>

      <Card title="补货建议" desc="近 30 日销量 + 库存 + 安全库存"
        actions={<div className="flex gap-2"><Button variant="ghost" onClick={() => qc.invalidateQueries({ queryKey: ["erp", "suggestions"] })}>刷新</Button><Button variant="ghost" onClick={() => generatePlans.mutate()}>固化为计划</Button></div>}>
        {sug?.agent_note && (
          <p className="mb-4 rounded-lg bg-accent/10 px-4 py-2.5 text-xs text-accent">规则说明：{sug.agent_note}</p>
        )}
        <Table<PurchaseSuggestion>
          rowKey={(s) => keyOf(s)}
          cols={[
            { key: "name", label: "商品 / 规格", render: (s) => <span className="font-medium">{s.name}</span> },
            { key: "stock", label: "库存", render: (s) => <span className={s.stock <= s.safety_stock ? "text-err" : ""}>{s.stock}</span> },
            { key: "velocity", label: "日销", render: (s) => (s.velocity_daily ?? 0).toFixed(2) },
            { key: "rp", label: "再订货点", render: (s) => <span className="font-medium">{s.reorder_point ?? "—"}</span> },
            { key: "onorder", label: "在途", render: (s) => s.on_order ?? 0 },
            { key: "sold", label: "30 日销量", render: (s) => s.sold_30d },
            { key: "urgency", label: "紧急度", render: (s) => <Badge tone={urgencyTone(s.urgency)}>{s.urgency === "urgent" ? "紧急" : s.urgency === "soon" ? "待补" : "充足"}</Badge> },
            { key: "suggest", label: "建议补货", render: (s) => <span className="font-semibold text-accent">{s.suggest_qty}</span> },
            { key: "qty", label: "采购数量", render: (s) => (
              <input type="number" min={0} className="w-24 rounded-md border border-border bg-surface px-2 py-1 text-sm"
                value={poItems[keyOf(s)] ?? ""} placeholder={String(s.suggest_qty)}
                onChange={(e) => setPoItems({ ...poItems, [keyOf(s)]: Number(e.target.value) })} />
            )},
          ]}
          rows={suggestions}
          loading={sugLoading}
          empty="库存充足，暂无补货建议"
        />
        {pickTotal > 0 && (
          <div className="mt-3 flex flex-wrap items-center justify-end gap-3">
            <span className="text-sm text-dim">已选 {pickTotal} 件</span>
            <label className="flex items-center gap-2 text-sm text-dim">
              采购币种
              <input
                className="w-24 rounded-md border border-border bg-surface px-2 py-1 text-sm uppercase"
                maxLength={3}
                placeholder="如 EUR"
                value={poCurrency}
                onChange={(e) => setPoCurrency(e.target.value.toUpperCase().replace(/[^A-Z]/g, ""))}
                aria-label="采购币种 ISO 4217 三位代码"
              />
            </label>
            {!ISO_CURRENCY_RE.test(poCurrency) && <span className="text-xs text-err">请输入 ISO 4217 三位币种代码</span>}
            <Button
              disabled={!ISO_CURRENCY_RE.test(poCurrency) || createPO.isPending}
              onClick={() => createPO.mutate({ items: poItems, currency: poCurrency })}
            >生成采购单</Button>
          </div>
        )}
      </Card>

      <Card title="补货计划" desc="建议先审批，再生成采购单">
        <Table<ReplenishmentPlan>
          rowKey={(p) => p.id}
          cols={[
            { key: "product", label: "商品", render: (p) => <span className="font-medium">{p.product_name || p.product_id.slice(0, 8)}</span> },
            { key: "stock", label: "可用 / 预占", render: (p) => `${p.available_stock} / ${p.reserved_stock}` },
            { key: "qty", label: "建议量", render: (p) => <span className="font-semibold text-accent">{p.recommended_qty}</span> },
            { key: "status", label: "状态", render: (p) => <Badge tone={statusTone(p.status)}>{p.status}</Badge> },
            { key: "op", label: "操作", render: (p) => <div className="flex gap-2">
              {p.status === "draft" && <Button variant="ghost" onClick={() => approvePlan.mutate(p.id)}>审批</Button>}
              {p.status === "approved" && <Button variant="ghost" onClick={() => orderPlan.mutate(p.id)}>生成采购单</Button>}
            </div> },
          ]}
          rows={plans?.plans ?? []}
          empty="暂无固化计划"
        />
      </Card>

      <Card title="采购单" desc="收货入库后自动增加库存并写流水">
        <Table<POrder>
          rowKey={(o) => o.id}
          cols={[
            { key: "po_no", label: "单号", render: (o) => <span className="font-medium">{o.po_no}</span> },
            { key: "supplier", label: "供应商", render: (o) => o.supplier_name || "—" },
            { key: "total", label: "金额", render: (o) => fmtPurchaseMoney(o.total_cents, o.currency) },
             { key: "status", label: "状态", render: (o) => <div><Badge tone={statusTone(o.status)}>{o.status}</Badge><span className="ml-1 text-xs text-dim">{o.supplier_status}</span>{isOverdue(o) && <span className="ml-1"><Badge tone="err">逾期</Badge></span>}</div> },
            { key: "expected", label: "预计到货", render: (o) => o.expected_at ? fmtTime(o.expected_at) : "—" },
            { key: "created", label: "创建时间", render: (o) => fmtTime(o.created_at) },
            { key: "op", label: "操作", render: (o) => (
              <div className="flex gap-2">
                 <Button variant="ghost" onClick={() => setDetailId(o.id)}>明细</Button>
                 {o.status === "draft" && <Button variant="ghost" onClick={() => issue.mutate(o.id)}>下发</Button>}
                 {o.status === "issued" && o.supplier_status === "submitted" && <Button variant="ghost" onClick={() => confirm.mutate(o.id)}>供应商确认</Button>}
                 {["draft", "issued", "partial"].includes(o.status) && (
                    <Button variant="ghost" onClick={() => receive.mutate({ id: o.id })}>收货入库</Button>
                 )}
                 {["draft", "issued", "partial"].includes(o.status) && <Button variant="ghost" onClick={() => cancel.mutate(o.id)}>取消</Button>}
              </div>
            )},
          ]}
          rows={orders}
          loading={posLoading}
          empty="暂无采购单，从补货建议生成"
        />
        <Pagination page={poPage} pageSize={20} total={pos?.total ?? 0} onPage={setPoPage} />
      </Card>

      <Modal open={!!detailId} onClose={() => setDetailId(null)} title={`采购单明细 · ${detail?.order.po_no ?? ""}`}>
        {detailLoading || !detail ? null : (
          <>
            <div className="mb-4 grid grid-cols-3 gap-3">
              <div className="rounded-lg bg-surface p-3 text-center">
                <p className="text-xs text-dim">供应商</p>
                <p className="mt-1 text-sm font-medium">{detail.order.supplier_name || "—"}</p>
              </div>
              <div className="rounded-lg bg-surface p-3 text-center">
                <p className="text-xs text-dim">金额</p>
                <p className="mt-1 text-sm font-medium">{fmtPurchaseMoney(detail.order.total_cents, detail.order.currency)}</p>
              </div>
              <div className="rounded-lg bg-surface p-3 text-center">
                <p className="text-xs text-dim">状态</p>
                <p className="mt-1"><Badge tone={statusTone(detail.order.status)}>{detail.order.status}</Badge></p>
              </div>
            </div>
            {detail.order.shipments.length > 0 && (
              <div className="mb-4 rounded-lg bg-surface p-3">
                <p className="mb-2 text-xs font-medium text-dim">供应商发货</p>
                <div className="space-y-2">
                  {detail.order.shipments.map((shipment) => (
                    <div key={shipment.id} className="flex items-center justify-between text-sm">
                      <span>{shipment.carrier || "—"} · {shipment.tracking_no}</span>
                      <span className="flex items-center gap-2"><Badge tone={statusTone(shipment.status)}>{shipment.status}</Badge>{shipment.tracking_status && <span className="text-xs text-dim">{shipment.tracking_status}</span>}<Button variant="ghost" onClick={() => pollShipment.mutate(shipment.id)}>刷新轨迹</Button><span className="text-xs text-dim">{fmtTime(shipment.delivered_at || shipment.shipped_at)}</span></span>
                    </div>
                  ))}
                </div>
              </div>
            )}
            {["issued", "partial"].includes(detail.order.status) && detail.order.shipments.length === 0 && (
              <div className="mb-4 rounded-lg bg-surface p-3">
                <p className="mb-2 text-xs font-medium text-dim">登记供应商发货</p>
                <div className="flex gap-2">
                  <input className="w-32 rounded-md border border-border bg-background px-2 py-1 text-sm"
                    placeholder="承运商" value={shipmentCarrier}
                    onChange={(e) => setShipmentCarrier(e.target.value)} />
                  <input className="min-w-0 flex-1 rounded-md border border-border bg-background px-2 py-1 text-sm"
                    placeholder="物流跟踪号" value={shipmentTrackingNo}
                    onChange={(e) => setShipmentTrackingNo(e.target.value)} />
                  <Button variant="ghost" disabled={!shipmentTrackingNo.trim()}
                    onClick={() => createShipment.mutate({ poId: detail.order.id, carrier: shipmentCarrier, trackingNo: shipmentTrackingNo.trim() })}>登记发货</Button>
                </div>
              </div>
            )}
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-border text-left text-xs text-dim">
                  <th className="px-2 py-2">商品</th><th className="px-2 py-2">数量</th>
                  <th className="px-2 py-2">单价</th><th className="px-2 py-2">已收</th>
                </tr>
              </thead>
              <tbody>
                 {detail.order.items.map((i) => (
                   <tr key={i.id} className="border-b border-border last:border-0">
                    <td className="px-2 py-2">{i.product_name || i.product_id.slice(0, 8)}</td>
                    <td className="px-2 py-2">{i.qty}</td>
                    <td className="px-2 py-2">{fmtPurchaseMoney(i.unit_price_cents, detail.order.currency)}</td>
                     <td className="px-2 py-2">
                       <Badge tone={i.received_qty >= i.qty ? "accent" : "warn"}>{i.received_qty}/{i.qty}</Badge><span className="ml-1 text-xs text-dim">合格 {i.accepted_qty} · 拒收 {i.rejected_qty} · 退 {i.returned_qty}</span>
                       {i.received_qty < i.qty && (
                         <span className="ml-2 inline-flex flex-wrap gap-1">
                           <input type="number" min={1} max={i.qty - i.received_qty}
                             className="w-16 rounded-md border border-border bg-surface px-1 py-0.5 text-xs"
                             placeholder="数量" value={receiveQty[i.id] ?? ""}
                             onChange={(e) => setReceiveQty({ ...receiveQty, [i.id]: Number(e.target.value) })} />
                           <select className="w-20 rounded-md border border-border bg-surface px-1 py-0.5 text-xs"
                             value={receiveQuality[i.id] ?? "accepted"}
                             onChange={(e) => setReceiveQuality({ ...receiveQuality, [i.id]: e.target.value as "accepted" | "rejected" })}>
                             <option value="accepted">合格</option><option value="rejected">拒收</option>
                           </select>
                           <input className="w-20 rounded-md border border-border bg-surface px-1 py-0.5 text-xs"
                             placeholder="批次" value={receiveLot[i.id] ?? ""}
                             onChange={(e) => setReceiveLot({ ...receiveLot, [i.id]: e.target.value })} />
                           <input className="w-28 rounded-md border border-border bg-surface px-1 py-0.5 text-xs"
                             placeholder="序列号(逗号)" value={receiveSerials[i.id] ?? ""}
                             onChange={(e) => setReceiveSerials({ ...receiveSerials, [i.id]: e.target.value })} />
                         </span>
                       )}
                     </td>
                  </tr>
               ))}
              </tbody>
            </table>
            {detail.order.items.some((i) => i.received_qty < i.qty) && (
              <div className="mt-4 flex justify-end">
                <Button variant="ghost" onClick={() => receive.mutate({
                  id: detail.order.id,
                  items: Object.entries(receiveQty)
                    .filter(([, qty]) => qty > 0)
                    .map(([item_id, qty]) => ({
                      item_id, qty, quality_status: receiveQuality[item_id] ?? "accepted",
                      lot_no: receiveLot[item_id] ?? "",
                      serial_numbers: (receiveSerials[item_id] ?? "").split(",").map((serial) => serial.trim()).filter(Boolean),
                    })),
                })}>提交分批收货</Button>
              </div>
            )}
            {detail.order.items.some((i) => i.received_qty > i.returned_qty) && (
              <div className="mt-4 rounded-lg bg-surface p-3">
                <p className="mb-2 text-xs font-medium text-dim">采购退供</p>
                <div className="mb-2 flex gap-2">
                  <input className="min-w-0 flex-1 rounded-md border border-border bg-background px-2 py-1 text-sm"
                    placeholder="退供原因" value={returnReason} onChange={(e) => setReturnReason(e.target.value)} />
                </div>
                <div className="flex flex-wrap items-center gap-2">
                  {detail.order.items.filter((i) => i.received_qty > i.returned_qty).map((i) => (
                    <input key={i.id} type="number" min={0} max={i.received_qty - i.returned_qty}
                      className="w-24 rounded-md border border-border bg-background px-2 py-1 text-xs"
                      placeholder={`${i.product_name.slice(0, 8)} 数量`}
                      value={returnQty[i.id] ?? ""}
                      onChange={(e) => setReturnQty({ ...returnQty, [i.id]: Number(e.target.value) })} />
                  ))}
                  <Button variant="ghost" onClick={() => returnPurchase.mutate({
                    poId: detail.order.id, reason: returnReason,
                    items: Object.entries(returnQty).filter(([, qty]) => qty > 0).map(([item_id, qty]) => ({ item_id, qty })),
                  })}>提交退供</Button>
                </div>
              </div>
            )}
            <div className="mt-4 rounded-lg bg-surface p-3">
              <p className="mb-2 text-xs font-medium text-dim">录入供应商发票</p>
              <div className="flex gap-2">
                <input className="min-w-0 flex-1 rounded-md border border-border bg-background px-2 py-1 text-sm"
                  placeholder="发票号" value={invoiceNo} onChange={(e) => setInvoiceNo(e.target.value)} />
                <input className="w-32 rounded-md border border-border bg-background px-2 py-1 text-sm"
                  type="number" min={0} placeholder={`金额（${detail.order.currency ?? "币种未设置"} 分）`} value={invoiceAmount}
                  onChange={(e) => setInvoiceAmount(e.target.value)} />
                <Button variant="ghost" disabled={!invoiceNo || invoiceAmount === "" || !detail.order.currency}
                  onClick={() => reconcile.mutate({ poId: detail.order.id, invoiceNo, amount: Number(invoiceAmount), currency: detail.order.currency })}>对账</Button>
              </div>
              {!detail.order.currency && <p className="mt-2 text-xs text-err">存量采购单未设置币种，不能进行金额对账。</p>}
            </div>
          </>
        )}
      </Modal>
    </div>
  );
}
