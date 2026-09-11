import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi } from "../api";
import { Badge, Card, PageHeader, Table, inputCls, useToast } from "../components/ui";

type ApacMethod = {
  code: string;
  kind: string;
  countries: string[];
  currencies: string[];
  cod: boolean;
  available: boolean;
  availability: string;
  selected_provider?: string;
};

export function ApacPaymentsPage() {
  const { api } = useAuth();
  const toast = useToast();
  const [code, setCode] = useState("card");
  const [provider, setProvider] = useState("stripe");
  const [country, setCountry] = useState("SG");
  const [currency, setCurrency] = useState("SGD");
  const methods = useQuery<{ methods: ApacMethod[] }>({
    queryKey: ["erp", "apac-payment-methods", country, currency],
    queryFn: async () => (await erpApi(api).apacPaymentMethods({ country, currency })) as { methods: ApacMethod[] },
  });
  const save = useMutation({
    mutationFn: () => erpApi(api).saveApacPaymentMethod({
      code, display_name: code, countries: [country],
      currencies: [currency], kind: code === "card" ? "online" : "wallet", cod: code === "cod",
      enabled: true, config: provider.trim() ? { provider: provider.trim() } : {},
    }),
    onSuccess: () => {
      methods.refetch();
      toast.ok("支付方式已保存");
    },
    onError: (error: any) => toast.err(error?.message ?? "保存失败"),
  });
  return (
    <div className="space-y-4">
      <PageHeader title="亚太支付" desc="支付方式由 Order 服务按目的国、币种和真实收单路由验算；未通过验算的方式不会进入商城结账。" />
      <Card title="支付方式">
        <div className="grid gap-3 md:grid-cols-4">
          <input className={inputCls} value={code} onChange={(e) => setCode(e.target.value)} placeholder="方式代码" />
          <input className={inputCls} value={provider} onChange={(e) => setProvider(e.target.value)} placeholder="收单方，如 stripe" />
          <input className={inputCls} value={country} onChange={(e) => setCountry(e.target.value.toUpperCase())} placeholder="国家" />
          <input className={inputCls} value={currency} onChange={(e) => setCurrency(e.target.value.toUpperCase())} placeholder="币种" />
        </div>
        <Button className="mt-3" disabled={save.isPending} onClick={() => save.mutate()}>保存支付方式</Button>
      </Card>
      <Card title="已注册方式">
        <Table
          rowKey={(r) => r.code}
          loading={methods.isLoading}
          error={methods.isError ? "加载失败" : null}
          onRetry={() => methods.refetch()}
          empty="暂无支付方式"
          rows={methods.data?.methods ?? []}
          cols={[
            { key: "code", label: "代码" },
            { key: "kind", label: "类型" },
            { key: "countries", label: "国家", render: (r: ApacMethod) => r.countries.join(", ") },
            { key: "currencies", label: "币种", render: (r: ApacMethod) => r.currencies.join(", ") },
            { key: "cod", label: "COD", render: (r: ApacMethod) => (r.cod ? "是" : "否") },
            { key: "availability", label: "商城路由", render: (r: ApacMethod) => (
              <Badge tone={r.available ? "accent" : "err"}>{r.available ? "可用" : r.availability}</Badge>
            ) },
          ]}
        />
      </Card>
    </div>
  );
}
