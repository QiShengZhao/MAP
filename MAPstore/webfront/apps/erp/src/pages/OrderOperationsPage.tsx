import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi } from "../api";
import { Card, PageHeader, inputCls, useToast } from "../components/ui";

export function OrderOperationsPage() {
  const { api } = useAuth();
  const toast = useToast();
  const [orderId, setOrderId] = useState("");
  const [itemId, setItemId] = useState("");
  const [qty, setQty] = useState("1");
  const [reason, setReason] = useState("");

  const split = useMutation({
    mutationFn: () => erpApi(api).splitOrder(orderId, { order_item_id: itemId, qty: Number(qty), reason }),
    onSuccess: () => toast.ok("拆单已提交"),
    onError: (error: any) => toast.err(error?.message ?? "操作失败"),
  });
  const reship = useMutation({
    mutationFn: () => erpApi(api).reshipOrder(orderId, { order_item_id: itemId, qty: Number(qty), reason }),
    onSuccess: () => toast.ok("补发已提交"),
    onError: (error: any) => toast.err(error?.message ?? "操作失败"),
  });
  const changeAddress = useMutation({
    mutationFn: () => erpApi(api).changeOrderAddress(orderId, { address: { line1: reason }, reason }),
    onSuccess: () => toast.ok("地址已更新"),
    onError: (error: any) => toast.err(error?.message ?? "操作失败"),
  });

  return (
    <div className="space-y-4">
      <PageHeader title="订单操作" desc="拆单、补发、改址、改品和合单服务层入口。" />
      <Card title="操作参数">
        <div className="grid gap-3 md:grid-cols-4">
          <input className={inputCls} value={orderId} onChange={(e) => setOrderId(e.target.value)} placeholder="订单 ID" />
          <input className={inputCls} value={itemId} onChange={(e) => setItemId(e.target.value)} placeholder="订单行 ID" />
          <input className={inputCls} value={qty} onChange={(e) => setQty(e.target.value)} type="number" min={1} />
          <input className={inputCls} value={reason} onChange={(e) => setReason(e.target.value)} placeholder="原因 / 新地址" />
        </div>
        <div className="mt-3 flex flex-wrap gap-2">
          <Button disabled={split.isPending} onClick={() => split.mutate()}>拆单</Button>
          <Button disabled={reship.isPending} onClick={() => reship.mutate()}>补发</Button>
          <Button disabled={changeAddress.isPending} onClick={() => changeAddress.mutate()}>改址</Button>
        </div>
      </Card>
    </div>
  );
}
