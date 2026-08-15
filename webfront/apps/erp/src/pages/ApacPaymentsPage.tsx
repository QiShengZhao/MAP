import { useState } from "react";
import { useMutation, useQuery } from "@tanstack/react-query";
import { Button, useAuth } from "@map/shared";
import { erpApi } from "../api";
import { Card, PageHeader, Table, inputCls, useToast } from "../components/ui";

type ApacMethod = {
  code: string;
  kind: string;
  countries: string[];
  currencies: string[];
  cod: boolean;
};

export function ApacPaymentsPage() {
  const { api } = useAuth();
  const toast = useToast();
  const [code, setCode] = useState("paynow");
  const [country, setCountry] = useState("SG");
  const [currency, setCurrency] = useState("SGD");
  const methods = useQuery<{ methods: ApacMethod[] }>({
    queryKey: ["erp", "apac-payment-methods", country],
    queryFn: async () => (await erpApi(api).apacPaymentMethods({ country })) as { methods: ApacMethod[] },
  });
  const save = useMutation({
    mutationFn: () => erpApi(api).saveApacPaymentMethod({
      code, display_name: code, countries: [country],
      currencies: [currency], kind: "wallet", cod: code === "cod",
      enabled: true, config: {},
    }),
    onSuccess: () => {
      methods.refetch();
      toast.ok("支付方式已保存");
    },
    onError: (error: any) => toast.err(error?.message ?? "保存失败"),
  });
  return (
    <div className="space-y-4">
      <PageHeader title="亚太支付" desc="本地支付方式注册与过滤。" />
      <Card title="支付方式">
        <div className="grid gap-3 md:grid-cols-3">
          <input className={inputCls} value={code} onChange={(e) => setCode(e.target.value)} placeholder="方式代码" />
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
          ]}
        />
      </Card>
    </div>
  );
}
