import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ApiClientError, Button, useAuth } from "@map/shared";
import { erpApi, type POrder, type PurchaseSuggestion } from "../api";
import { Badge, Card, Modal, PageHeader, Pagination, Table, fmtMoney, fmtTime, statusTone, useToast } from "../components/ui";

export function PurchasePage() {
  const { api } = useAuth();
  const qc = useQueryClient();
  const toast = useToast();
  const [poItems, setPoItems] = useState<Record<string, number>>({});
  const [detailId, setDetailId] = useState<string | null>(null);
  const [poPage, setPoPage] = useState(1);

  const { data: sug, isLoading: sugLoading } = useQuery({ queryKey: ["erp", "suggestions"], queryFn: () => erpApi(api).suggestions() });
  const { data: pos, isLoading: posLoading } = useQuery({ queryKey: ["erp", "pos", poPage], queryFn: () => erpApi(api).purchaseOrders({ page: poPage, page_size: 20 }) });
  const { data: detail, isLoading: detailLoading } = useQuery({
    queryKey: ["erp", "po", detailId],
    queryFn: () => erpApi(api).purchaseOrderDetail(detailId!),
    enabled: !!detailId,
  });

  const invalidate = () => qc.invalidateQueries({ queryKey: ["erp"] });
  const createPO = useMutation({
    mutationFn: (items: Record<string, number>) =>
      erpApi(api).createPurchaseOrder({
        items: Object.entries(items)
          .filter(([, qty]) => (qty || 0) > 0)
          .map(([key, qty]) => {
            const [product_id, variant_id = ""] = key.split("#");
            return { product_id, variant_id, qty };
          }),
      }),
    onSuccess: () => { invalidate(); toast.ok("采购单已创建"); setPoItems({}); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "创建失败"),
  });
  const receive = useMutation({
    mutationFn: (poId: string) => erpApi(api).receivePurchase(poId),
    onSuccess: (r) => { invalidate(); toast.ok(`已收货入库（${r.status}）`); },
    onError: (e) => toast.err(e instanceof ApiClientError ? e.message : "收货失败"),
  });

  const suggestions = sug?.suggestions ?? [];
  const orders = pos?.orders ?? [];
  const pickTotal = Object.values(poItems).reduce((a, b) => a + (b || 0), 0);
  const keyOf = (s: PurchaseSuggestion) => `${s.product_id}#${s.variant_id ?? ""}`;
  const urgencyTone = (u?: string): "err" | "warn" | "accent" =>
    u === "urgent" ? "err" : u === "soon" ? "warn" : "accent";

  return (
    <div className="space-y-4">
      <PageHeader title="智能采购" desc="AI 补货建议 → 采购单 → 收货入库联动库存"
        actions={sug?.agent_note ? <span className="text-xs text-dim">🤖 建议由 Agent 生成</span> : undefined} />

      <Card title="补货建议" desc="近 30 日销量 + 库存 + 安全库存"
        actions={<Button variant="ghost" onClick={() => qc.invalidateQueries({ queryKey: ["erp", "suggestions"] })}>刷新</Button>}>
        {sug?.agent_note && (
          <p className="mb-4 rounded-lg bg-accent/10 px-4 py-2.5 text-xs text-accent">🤖 {sug.agent_note}</p>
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
          <div className="mt-3 flex items-center justify-end gap-3">
            <span className="text-sm text-dim">已选 {pickTotal} 件</span>
            <Button onClick={() => createPO.mutate(poItems)}>生成采购单</Button>
          </div>
        )}
      </Card>

      <Card title="采购单" desc="收货入库后自动增加库存并写流水">
        <Table<POrder>
          rowKey={(o) => o.id}
          cols={[
            { key: "po_no", label: "单号", render: (o) => <span className="font-medium">{o.po_no}</span> },
            { key: "supplier", label: "供应商", render: (o) => o.supplier_name || "—" },
            { key: "total", label: "金额", render: (o) => fmtMoney(o.total_cents) },
            { key: "status", label: "状态", render: (o) => <Badge tone={statusTone(o.status)}>{o.status}</Badge> },
            { key: "created", label: "创建时间", render: (o) => fmtTime(o.created_at) },
            { key: "op", label: "操作", render: (o) => (
              <div className="flex gap-2">
                <Button variant="ghost" onClick={() => setDetailId(o.id)}>明细</Button>
                {["draft", "issued", "partial"].includes(o.status) && (
                  <Button variant="ghost" onClick={() => receive.mutate(o.id)}>收货入库</Button>
                )}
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
                <p className="mt-1 text-sm font-medium">{fmtMoney(detail.order.total_cents)}</p>
              </div>
              <div className="rounded-lg bg-surface p-3 text-center">
                <p className="text-xs text-dim">状态</p>
                <p className="mt-1"><Badge tone={statusTone(detail.order.status)}>{detail.order.status}</Badge></p>
              </div>
            </div>
            <table className="w-full text-sm">
              <thead>
                <tr className="border-b border-border text-left text-xs text-dim">
                  <th className="px-2 py-2">商品</th><th className="px-2 py-2">数量</th>
                  <th className="px-2 py-2">单价</th><th className="px-2 py-2">已收</th>
                </tr>
              </thead>
              <tbody>
                {detail.order.items.map((i, idx) => (
                  <tr key={idx} className="border-b border-border last:border-0">
                    <td className="px-2 py-2">{i.product_name || i.product_id.slice(0, 8)}</td>
                    <td className="px-2 py-2">{i.qty}</td>
                    <td className="px-2 py-2">{fmtMoney(i.unit_price_cents)}</td>
                    <td className="px-2 py-2">
                      <Badge tone={i.received_qty >= i.qty ? "accent" : "warn"}>{i.received_qty}/{i.qty}</Badge>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </>
        )}
      </Modal>
    </div>
  );
}
