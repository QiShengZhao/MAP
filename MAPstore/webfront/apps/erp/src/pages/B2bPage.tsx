import { useState } from "react";
import { useMutation } from "@tanstack/react-query";
import { Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi } from "../api";
import { Card, PageHeader, inputCls, useToast } from "../components/ui";

export function B2bPage() {
  const { api } = useAuth();
  const toast = useToast();
  const [productId, setProductId] = useState("");
  const [minQty, setMinQty] = useState("10");
  const [price, setPrice] = useState("900");
  const [contactId, setContactId] = useState("");
  const [quoteText, setQuoteText] = useState(
    JSON.stringify([{ product_id: "", qty: 10 }], null, 2),
  );
  const tier = useMutation({
    mutationFn: () => erpApi(api).saveB2bPriceTier({
      product_id: productId, min_qty: Number(minQty), unit_price_cents: Number(price),
      currency: "USD", active: true,
    }),
    onSuccess: () => toast.ok("阶梯价已保存"),
    onError: (error: any) => toast.err(error?.message ?? "保存失败"),
  });
  const quote = useMutation({
    mutationFn: () => erpApi(api).createB2bQuote({
      contact_id: contactId, lines: JSON.parse(quoteText),
      moq: Number(minQty), currency: "USD", credit_terms_days: 30,
    }),
    onSuccess: (r) => toast.ok(`报价单已创建：${JSON.stringify(r)}`),
    onError: (error: any) => toast.err(error?.message ?? "报价创建失败"),
  });
  return (
    <div className="space-y-4">
      <PageHeader title="B2B 批发" desc="阶梯价、MOQ 和报价审批。" />
      <Card title="阶梯价">
        <div className="grid gap-3 md:grid-cols-3">
          <input className={inputCls} value={productId} onChange={(e) => setProductId(e.target.value)} placeholder="商品 ID" />
          <input className={inputCls} value={minQty} onChange={(e) => setMinQty(e.target.value)} type="number" min={1} />
          <input className={inputCls} value={price} onChange={(e) => setPrice(e.target.value)} type="number" min={0} />
        </div>
        <Button className="mt-3" disabled={tier.isPending} onClick={() => tier.mutate()}>保存阶梯价</Button>
      </Card>
      <Card title="创建报价">
        <div className="grid gap-3 md:grid-cols-2">
          <input className={inputCls} value={contactId} onChange={(e) => setContactId(e.target.value)} placeholder="联系人 ID" />
          <textarea className={`${inputCls} min-h-[140px] font-mono text-xs`} value={quoteText} onChange={(e) => setQuoteText(e.target.value)} />
        </div>
        <Button className="mt-3" disabled={quote.isPending} onClick={() => quote.mutate()}>创建报价</Button>
      </Card>
    </div>
  );
}
