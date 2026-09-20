import { useState } from "react";
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { Button } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { erpApi } from "../api";
import { Card, PageHeader, Table, inputCls, useToast } from "../components/ui";

type CarrierRoute = {
  carrier_code: string;
  service_level: string;
  priority: number;
};

export function WarehouseRoutingPage() {
  const { api } = useAuth();
  const toast = useToast();
  const qc = useQueryClient();
  const [country, setCountry] = useState("SG");
  const [carrierCode, setCarrierCode] = useState("ninja");
  const [serviceLevel, setServiceLevel] = useState("standard");
  const [cod, setCod] = useState(false);
  const routes = useQuery<{ routes: CarrierRoute[] }>({
    queryKey: ["erp", "apac-carrier-routes", country, cod],
    queryFn: async () => (await erpApi(api).apacCarrierRoutes(country, cod)) as { routes: CarrierRoute[] },
  });
  const save = useMutation({
    mutationFn: () => erpApi(api).saveApacCarrierRoute({
      country, carrier_code: carrierCode, service_level: serviceLevel,
      priority: 100, cod_supported: cod, active: true, config: {},
    }),
    onSuccess: () => {
      qc.invalidateQueries({ queryKey: ["erp", "apac-carrier-routes"] });
      toast.ok("承运商路由已保存");
    },
    onError: (error: any) => toast.err(error?.message ?? "保存失败"),
  });
  return (
    <div className="space-y-4">
      <PageHeader title="分仓路由" desc="亚太承运商路由配置与预览。" />
      <Card title="路由配置">
        <div className="grid gap-3 md:grid-cols-4">
          <input className={inputCls} value={country} onChange={(e) => setCountry(e.target.value.toUpperCase())} placeholder="国家，如 SG" />
          <input className={inputCls} value={carrierCode} onChange={(e) => setCarrierCode(e.target.value)} placeholder="承运商代码" />
          <input className={inputCls} value={serviceLevel} onChange={(e) => setServiceLevel(e.target.value)} placeholder="服务等级" />
          <label className="flex items-center gap-2 text-sm">
            <input type="checkbox" checked={cod} onChange={(e) => setCod(e.target.checked)} />
            支持 COD
          </label>
        </div>
        <Button className="mt-3" disabled={save.isPending} onClick={() => save.mutate()}>
          {save.isPending ? "保存中…" : "保存路由"}
        </Button>
      </Card>
      <Card title="当前路由">
        <Table
          rowKey={(r: CarrierRoute) => `${r.carrier_code}-${r.service_level}`}
          loading={routes.isLoading}
          error={routes.isError ? "路由加载失败" : null}
          onRetry={() => routes.refetch()}
          empty="暂无匹配路由"
          rows={routes.data?.routes ?? []}
          cols={[
            { key: "carrier_code", label: "承运商" },
            { key: "service_level", label: "服务等级" },
            { key: "priority", label: "优先级" },
          ]}
        />
      </Card>
    </div>
  );
}
