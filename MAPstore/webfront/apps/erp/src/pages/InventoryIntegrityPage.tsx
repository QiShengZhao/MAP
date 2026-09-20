import { LotReceipts } from "../components/LotReceipts";
import { Link } from "react-router-dom";
import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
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
  const backorder = useMutation({
    mutationFn: () => erpApi(api).registerBackorder({
      product_id: productId, variant_id: variantId, qty: Number(qty),
    }),
    onSuccess: () => toast.ok("缺货登记已提交"),
    onError: (error: any) => toast.err(error?.message ?? "登记失败"),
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
          <Link to="/products">到商品中心配置预售窗口和额度</Link>
          <Button disabled={backorder.isPending} onClick={() => backorder.mutate()}>缺货登记</Button>

        </div>
        {sellable !== null && <p className="mt-3 text-sm">{sellable ? "当前可售" : "当前不可售"}</p>}
      </Card>
      {productId && <LotReceipts productId={productId}/>}
      <p className="text-sm text-muted">发货时自动分配有效批次并扣减库存；此处不手动占用订单批次。</p>
    </div>
  );
}
