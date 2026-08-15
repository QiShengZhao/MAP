import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Button, useAuth } from "@map/shared";
import { erpApi } from "../api";
import { Card, PageHeader, inputCls, useToast } from "../components/ui";

export function InventoryIntegrityPage() {
  const { api } = useAuth();
  const toast = useToast();
  const [productId, setProductId] = useState("");
  const [variantId, setVariantId] = useState("");
  const [qty, setQty] = useState("1");
  const [sellable, setSellable] = useState<boolean | null>(null);

  const check = useMutation({
    mutationFn: () => erpApi(api).inventorySellable(productId, variantId),
    onSuccess: (data) => setSellable(data.sellable),
    onError: (error: any) => toast.err(error?.message ?? "查询失败"),
  });
  const presale = useMutation({
    mutationFn: () => erpApi(api).setPresaleWindow({
      product_id: productId, variant_id: variantId, starts_at: null,
      ends_at: null, sellable: true,
    }),
    onSuccess: () => toast.ok("预售窗口已设置"),
    onError: (error: any) => toast.err(error?.message ?? "设置失败"),
  });
  const backorder = useMutation({
    mutationFn: () => erpApi(api).registerBackorder({
      product_id: productId, variant_id: variantId, qty: Number(qty),
    }),
    onSuccess: () => toast.ok("缺货登记已提交"),
    onError: (error: any) => toast.err(error?.message ?? "登记失败"),
  });
  const allocate = useMutation({
    mutationFn: () => erpApi(api).allocateLot({
      product_id: productId, variant_id: variantId, qty: Number(qty),
    }),
    onSuccess: () => toast.ok("批次已按 FIFO 分配"),
    onError: (error: any) => toast.err(error?.message ?? "分配失败"),
  });
  return (
    <div className="space-y-4">
      <PageHeader title="库存完整性" desc="预售、缺货登记和批次/效期 FIFO。" />
      <Card title="库存参数">
        <div className="grid gap-3 md:grid-cols-3">
          <input className={inputCls} value={productId} onChange={(e) => setProductId(e.target.value)} placeholder="商品 ID" />
          <input className={inputCls} value={variantId} onChange={(e) => setVariantId(e.target.value)} placeholder="规格 ID（可选）" />
          <input className={inputCls} value={qty} onChange={(e) => setQty(e.target.value)} type="number" min={1} />
        </div>
        <div className="mt-3 flex flex-wrap gap-2">
          <Button disabled={check.isPending} onClick={() => check.mutate()}>检查可售</Button>
          <Button disabled={presale.isPending} onClick={() => presale.mutate()}>设置预售</Button>
          <Button disabled={backorder.isPending} onClick={() => backorder.mutate()}>缺货登记</Button>
          <Button disabled={allocate.isPending} onClick={() => allocate.mutate()}>FIFO 分配</Button>
        </div>
        {sellable !== null && <p className="mt-3 text-sm">{sellable ? "当前可售" : "当前不可售"}</p>}
      </Card>
    </div>
  );
}
