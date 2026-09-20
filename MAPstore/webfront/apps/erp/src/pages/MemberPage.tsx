import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi } from "../api";
import { Card, PageHeader, inputCls, useToast } from "../components/ui";

export function MemberPage() {
  const { api } = useAuth();
  const toast = useToast();
  const [contactId, setContactId] = useState("");
  const [points, setPoints] = useState("0");
  const [credit, setCredit] = useState("0");
  const [productId, setProductId] = useState("");
  const pointsMutation = useMutation({
    mutationFn: () => erpApi(api).adjustCustomerPoints({
      contact_id: contactId, delta: Number(points), reason: "manual",
      idempotency_key: crypto.randomUUID(),
    }),
    onSuccess: () => toast.ok("积分已调整"),
    onError: (error: any) => toast.err(error?.message ?? "积分调整失败"),
  });
  const creditMutation = useMutation({
    mutationFn: () => erpApi(api).adjustStoreCredit({
      contact_id: contactId, amount_cents: Number(credit), reason: "manual",
      idempotency_key: crypto.randomUUID(),
    }),
    onSuccess: () => toast.ok("储值已调整"),
    onError: (error: any) => toast.err(error?.message ?? "储值调整失败"),
  });
  const subMutation = useMutation({
    mutationFn: () => erpApi(api).createCustomerSubscription({
      contact_id: contactId, product_id: productId, interval: "month",
      quantity: 1,
    }),
    onSuccess: () => toast.ok("订阅已创建"),
    onError: (error: any) => toast.err(error?.message ?? "订阅创建失败"),
  });
  return (
    <div className="space-y-4">
      <PageHeader title="客户与会员" desc="积分、储值和订阅复购。" />
      <Card title="会员参数">
        <div className="grid gap-3 md:grid-cols-4">
          <input className={inputCls} value={contactId} onChange={(e) => setContactId(e.target.value)} placeholder="联系人 ID" />
          <input className={inputCls} value={points} onChange={(e) => setPoints(e.target.value)} type="number" />
          <input className={inputCls} value={credit} onChange={(e) => setCredit(e.target.value)} type="number" />
          <input className={inputCls} value={productId} onChange={(e) => setProductId(e.target.value)} placeholder="订阅商品 ID" />
        </div>
        <div className="mt-3 flex flex-wrap gap-2">
          <Button disabled={pointsMutation.isPending} onClick={() => pointsMutation.mutate()}>调整积分</Button>
          <Button disabled={creditMutation.isPending} onClick={() => creditMutation.mutate()}>调整储值</Button>
          <Button disabled={subMutation.isPending} onClick={() => subMutation.mutate()}>创建订阅</Button>
        </div>
      </Card>
    </div>
  );
}
