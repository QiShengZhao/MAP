import { useCommerceAuth as useAuth } from "../commerceAuth";
import { useQuery } from "@tanstack/react-query";
import { erpApi } from "../api";
import { Badge, Card, Empty, ErrorBox, Loading, PageHeader, Stat, Table } from "../components/ui";

const LABELS: Record<string, string> = { exposure: "曝光", click: "点击", add_to_cart: "加购", checkout: "结算", order: "订单" };

export function ReportsPage() {
  const { api } = useAuth();
  const client = erpApi(api);
  const daily = useQuery({ queryKey: ["merchant-daily-report"], queryFn: () => client.merchantDailyReport() });
  const funnel = useQuery({ queryKey: ["conversion-funnel-report"], queryFn: () => client.conversionFunnelReport() });
  const inventory = useQuery({ queryKey: ["inventory-turnover-report"], queryFn: () => client.inventoryTurnoverReport() });
  const d = daily.data ?? {};
  const i = inventory.data ?? {};
  return <div>
    <PageHeader title="标准经营报表" desc="日报、转化漏斗、库存周转；指标全部来自 Metric Registry / Data API" />
    <div className="grid gap-4 md:grid-cols-4">
      <Stat label="GMV" value={`${Number(d.gmv_cents ?? 0).toLocaleString()} 分`} sub="经营日报" />
      <Stat label="毛利" value={`${Number(d.gross_profit_cents ?? 0).toLocaleString()} 分`} />
      <Stat label="订单数" value={Number(d.order_count ?? 0).toLocaleString()} />
      <Stat label="退款率" value={`${(Number(d.refund_rate ?? 0) * 100).toFixed(2)}%`} />
    </div>
    <div className="mt-5 grid gap-5 xl:grid-cols-2">
      <Card title="转化漏斗" desc="曝光 → 点击 → 加购 → 结算 → 订单">
        {funnel.isLoading ? <Loading /> : funnel.isError ? <ErrorBox msg="漏斗加载失败" onRetry={() => funnel.refetch()} /> :
          (funnel.data?.stages ?? []).length === 0 ? <Empty /> : <Table rowKey={(r) => r.stage} rows={funnel.data!.stages} cols={[
            { key: "stage", label: "阶段", render: (r) => <span className="font-medium">{LABELS[r.stage] ?? r.stage}</span> },
            { key: "count", label: "数量", render: (r) => r.count.toLocaleString() },
            { key: "conversion_rate", label: "环比转化", render: (r) => r.conversion_rate == null ? <span className="text-dim">—</span> : <Badge>{(r.conversion_rate * 100).toFixed(2)}%</Badge> },
          ]} />}
      </Card>
      <Card title="库存周转" desc="周转天数与呆滞库存预警">
        {inventory.isLoading ? <Loading /> : inventory.isError ? <ErrorBox msg="库存报表加载失败" onRetry={() => inventory.refetch()} /> : <div className="grid gap-4 sm:grid-cols-3">
          <Stat label="周转天数" value={`${Number(i.turnover_days ?? 0).toFixed(1)} 天`} />
          <Stat label="可用库存" value={Number(i.available_inventory ?? 0).toLocaleString()} />
          <Stat label="呆滞 SKU" value={Number(i.stagnant_sku_count ?? 0).toLocaleString()} sub={i.stale_warning ? "需要关注" : "正常"} />
        </div>}
      </Card>
    </div>
    {daily.isError && <p className="mt-4 text-sm text-err">日报暂时无法加载，请稍后重试。</p>}
  </div>;
}
