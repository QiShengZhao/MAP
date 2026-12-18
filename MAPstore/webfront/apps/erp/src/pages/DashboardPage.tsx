import { useQuery } from "@tanstack/react-query";
import { useId, useState } from "react";
import { Link } from "react-router-dom";
import {
  ArrowUpRight, ChartNoAxesCombined, ChevronRight, CircleCheck, CreditCard, FileText,
  FileUp, Info, Monitor, PackageCheck, PackagePlus, PackageSearch, RefreshCw, Truck,
} from "lucide-react";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { canAccessErpRoute, canAccessWorkspaceTab, ERP_WORKSPACE_TABS } from "../navigation";
import { erpApi, type TrendPoint } from "../api";
import { Badge, Card, Empty, ErrorBox, Loading, PageHeader, Table, fmtMoney } from "../components/ui";

const CHANNEL_STATUS_LABEL: Record<string, string> = {
  connected: "已验证",
  configured: "待验证",
  not_configured: "未配置",
  unavailable: "不可用",
};

function channelStatusTone(status: string) {
  if (status === "connected") return "accent" as const;
  if (status === "configured") return "warn" as const;
  if (status === "unavailable") return "err" as const;
  return "neutral" as const;
}

function TrendChart({ points }: { points: TrendPoint[] }) {
  const gradientId = useId();
  if (points.length === 0) return <Empty label="暂无销售记录" />;
  const values = points.map(point => point.gmv_cents);
  if (!values.every(Number.isFinite)) return <ErrorBox msg="销售额数据不完整，无法绘制趋势。" />;
  const min = Math.min(...values, 0);
  const max = Math.max(...values, 0);
  const range = max - min;
  const y = (value: number) => range ? (max - value) * 100 / range : 100;
  const step = 100 / points.length;
  const x = (index: number) => step * (index + 0.5);
  const line = values.map((value, index) => `${x(index)},${y(value)}`).join(" ");
  const axis = new Intl.NumberFormat("zh-CN", { notation: "compact", maximumFractionDigits: 2 });
  const tickCount = Math.min(4, range);
  const ticks = Array.from({ length: tickCount + 1 }, (_, i) => min + Math.round(range * i / (tickCount || 1)));
  return (
    <div className="tnum text-xs text-dim">
      <div className="relative mb-9 ml-14 mt-4 h-36" role="img" aria-label={`近 ${points.length} 日 GMV 趋势，具体数值见下方表格`}>
        {ticks.map(tick => (
          <div key={tick} style={{ top: `${y(tick)}%` }} className="absolute inset-x-0 border-t border-dashed border-border">
            <span className="absolute right-full mr-2 -translate-y-1/2">{axis.format(tick / 100)}</span>
          </div>
        ))}
        {!range && <span className="absolute inset-0 grid place-items-center">最近 {points.length} 天的销售额均为 0</span>}
        <svg viewBox="0 0 100 100" preserveAspectRatio="none" className="absolute h-full w-full overflow-visible text-accent">
          <defs>
            <linearGradient id={gradientId} x2="0" y2="1">
              <stop stopColor="currentColor" stopOpacity=".19" />
              <stop offset="1" stopColor="currentColor" stopOpacity=".02" />
            </linearGradient>
          </defs>
          <polygon points={`${x(0)},${y(0)} ${line} ${x(points.length - 1)},${y(0)}`} fill={`url(#${gradientId})`} />
          <polyline points={line} fill="none" stroke="currentColor" strokeWidth="2.5" vectorEffect="non-scaling-stroke" strokeLinejoin="round" />
        </svg>
        <div className="absolute inset-0 flex">
          {points.map((point, index) => (
            <div className="group relative flex-1" key={point.date}>
              <span className="absolute left-1/2 h-2 w-2 -translate-x-1/2 -translate-y-1/2 rounded-full border-2 border-accent bg-white group-hover:ring-4 group-hover:ring-accent/15" style={{ top: `${y(point.gmv_cents)}%` }} />
              {(points.length <= 7 || index % 5 === 0 || index === points.length - 1) && (
                <span className="absolute left-1/2 top-full mt-3 -translate-x-1/2 whitespace-nowrap">{point.date.slice(-5)}</span>
              )}
              <span className={`pointer-events-none absolute -top-2 z-10 hidden whitespace-nowrap rounded-md bg-text px-2 py-1.5 text-white shadow-md group-hover:block ${index >= points.length / 2 ? "right-1/2" : "left-1/2"}`}>
                {point.date} · {fmtMoney(point.gmv_cents)}
              </span>
            </div>
          ))}
        </div>
      </div>
      <details>
        <summary className="w-fit cursor-pointer hover:text-accent">查看每日数值</summary>
        <table className="mt-2 w-full text-left">
          <caption className="sr-only">每日销售金额</caption>
          <thead><tr><th className="p-2">日期</th><th className="p-2 text-right">销售金额</th></tr></thead>
          <tbody>{points.map(point => (
            <tr key={point.date}><td className="p-2">{point.date}</td><td className="p-2 text-right">{fmtMoney(point.gmv_cents)}</td></tr>
          ))}</tbody>
        </table>
      </details>
    </div>
  );
}

function Freshness({ generatedAt, receivedAt, failed }: { generatedAt?: string; receivedAt?: number; failed: boolean }) {
  if (failed) return <span className="text-err">数据新鲜度不可用：健康检查 API 请求失败</span>;
  if (generatedAt) return <span>服务端生成：{new Date(generatedAt).toLocaleString()} · 来源：ERP API</span>;
  if (receivedAt) return <span>客户端收到：{new Date(receivedAt).toLocaleString()} · 服务端未返回生成时间</span>;
  return <span>数据新鲜度不可用：等待 ERP API 返回</span>;
}

export function DashboardPage() {
  const { api, session } = useAuth();
  const [days, setDays] = useState(7);
  const allowed = (to: string) => {
    const [route, search] = to.split("?");
    const tab = ERP_WORKSPACE_TABS[route]?.find(item => item.key === new URLSearchParams(search).get("tab"));
    return !!session && (tab ? canAccessWorkspaceTab(route, tab, session.role, session.isPlatformAdmin) : canAccessErpRoute(route, session.role, session.isPlatformAdmin));
  };
  const ovQuery = useQuery({ queryKey: ["erp", "overview"], queryFn: () => erpApi(api).statsOverview() });
  const trendQuery = useQuery({ queryKey: ["erp", "trend", days], queryFn: () => erpApi(api).statsTrend(days) });
  const commerceQuery = useQuery({ queryKey: ["erp", "commerce-overview"], queryFn: () => erpApi(api).commerceOverview() });
  const connectionsQuery = useQuery({ queryKey: ["erp", "channel-connections"], queryFn: () => erpApi(api).channelConnections() });
  const healthQuery = useQuery({ queryKey: ["erp", "ops-health"], queryFn: () => erpApi(api).opsHealth() });
  const ov = ovQuery.isSuccess ? ovQuery.data : undefined;
  const commerce = commerceQuery.isSuccess ? commerceQuery.data : undefined;
  const health = healthQuery.isSuccess ? healthQuery.data : undefined;
  const checks = health?.checks ?? {};
  const anomalies = [
    { label: "业务事件投递失败", count: checks.outbox_failed, to: "/exceptions", tone: "err" as const },
    { label: "待处理审批", count: checks.pending_approvals, to: "/exceptions", tone: "warn" as const },
    { label: "逾期采购", count: checks.overdue_purchase_orders, to: "/sourcing?tab=purchase", tone: "warn" as const },
    { label: "等待连接器跟进", count: checks.follow_ups_awaiting_connector, to: "/sourcing?tab=purchase", tone: "warn" as const },
    { label: "刊登失败", count: commerce?.exceptions.failed_listing, to: "/stock?tab=listing", tone: "err" as const },
    { label: "采集失败", count: commerce?.exceptions.failed_collection, to: "/stock?tab=collection", tone: "err" as const },
    { label: "低库存", count: commerce?.inventory.low_stock, to: "/stock?tab=inventory", tone: "warn" as const },
  ].filter((item) => typeof item.count === "number" && item.count > 0 && allowed(item.to));
  const anomalyLinks = anomalies.map(item => (
    <Link key={item.label} to={item.to} className="flex items-center justify-between gap-2 py-1.5 text-sm hover:text-accent">
      {item.label}<Badge tone={item.tone}>{item.count}</Badge>
    </Link>
  ));
  const queries = [
    { label: "店铺概况", query: commerceQuery },
    { label: "经营总览与榜单", query: ovQuery },
    { label: "异常检查", query: healthQuery },
    { label: "销售趋势", query: trendQuery },
    { label: "渠道连接", query: connectionsQuery },
  ];
  const failures = queries.filter(({ query }) => query.isError);
  const refreshing = queries.some(({ query }) => query.isFetching);
  const refresh = () => queries.forEach(({ query }) => void query.refetch());
  const tasks = [
    { label: "待发货订单", value: commerce?.orders.awaiting_fulfillment, query: commerceQuery, to: "/logistics?tab=fulfillment", icon: PackageCheck, color: "bg-blue-50 text-accent" },
    { label: "低库存预警", value: commerce?.inventory.low_stock, query: commerceQuery, to: "/stock?tab=inventory", icon: PackageSearch, color: "bg-amber-50 text-amber-700" },
    { label: "待处理上架", value: ov?.pending_listing_tasks, query: ovQuery, to: "/stock?tab=listing", icon: PackagePlus, color: "bg-violet-50 text-violet-600" },
    { label: "运输中订单", value: commerce?.orders.in_transit, query: commerceQuery, to: "/logistics?tab=monitor", icon: Truck, color: "bg-teal-50 text-teal-700" },
  ];
  const quickActions = [
    { label: "处理待发货", to: "/logistics?tab=fulfillment", icon: Truck },
    { label: "导入商品", to: "/stock?tab=products", icon: FileUp },
    { label: "生成外贸单据", to: "/logistics?tab=documents", icon: FileText },
    { label: "检查支付配置", to: "/store?tab=settlement", icon: CreditCard },
  ].filter(action => allowed(action.to));
  const moreActions = [
    ["补货建议", "/sourcing?tab=purchase"], ["刊登上货", "/stock?tab=listing"],
    ["货源采集", "/stock?tab=collection"], ["库存预警", "/stock?tab=inventory"],
    ["商品管理", "/stock?tab=products"], ["复制商品", "/stock?tab=migration"],
    ["经营问数", "/stats"], ["店铺资料", "/store?tab=profile"],
  ].filter(([, to]) => allowed(to));
  const summary = [
    ["在售商品", commerce?.products.active], ["可用库存", commerce?.inventory.available],
    ["预占库存", commerce?.inventory.reserved], ["待履约", commerce?.orders.awaiting_fulfillment],
    ["运输中", commerce?.orders.in_transit], ["异常任务", commerce ? commerce.exceptions.failed_listing + commerce.exceptions.failed_collection : undefined],
  ];
  const performance = [
    ["30 日销量", ov?.sold_30d],
    ["30 日 GMV", ov?.gmv_cents != null ? fmtMoney(ov.gmv_cents) : undefined],
    ["30 日预估利润", ov?.profit_cents != null ? fmtMoney(ov.profit_cents) : undefined],
  ];
  const moreLinks = moreActions.length > 0 && <Card title="更多经营入口">
    <div className={`grid gap-2 ${ovQuery.isError ? "grid-cols-4" : "grid-cols-2"}`}>
      {moreActions.map(([label, to]) => (
        <Link key={to} to={to} className="flex items-center justify-between rounded-lg bg-surface px-2.5 py-2.5 text-[13px] hover:text-accent">
          {label}<ChevronRight aria-hidden size={14} />
        </Link>
      ))}
    </div>
  </Card>;

  return (
    <div className="space-y-4">
      <PageHeader title="经营工作台" actions={<>
        <button type="button" aria-label="刷新工作台数据" title="刷新工作台数据" disabled={refreshing} onClick={refresh}
          className="grid h-9 w-9 place-items-center rounded-lg border border-border bg-panel text-dim hover:text-accent disabled:cursor-wait">
          <RefreshCw aria-hidden size={16} className={refreshing ? "motion-safe:animate-spin" : ""} />
        </button>
        {allowed("/stats") && <Link to="/stats" className="inline-flex h-9 items-center gap-2 rounded-lg border border-border bg-panel px-3 text-sm hover:border-accent hover:text-accent">
          <ChartNoAxesCombined aria-hidden size={16} />查看完整分析
        </Link>}
        {allowed("/screen") && <Link to="/screen" className="inline-flex h-9 items-center gap-2 rounded-lg bg-accent px-3 text-sm font-medium text-white hover:bg-accent/90">
          <Monitor aria-hidden size={16} />打开经营大屏
        </Link>}
      </>} />

      {failures.length > 0 && (
        <div role="alert" className="flex items-center gap-2 rounded-lg border border-amber-200 bg-amber-50 px-4 py-2.5 text-[13px] text-amber-900">
          <Info aria-hidden size={16} className="shrink-0" />
          <span>{failures.map(({ label }) => label).join("、")}暂不可用，缺失数据以“—”显示。</span>
          <button type="button" disabled={refreshing} onClick={() => failures.forEach(({ query }) => void query.refetch())}
            className="ml-auto shrink-0 rounded px-2 py-1 font-semibold hover:bg-amber-100 disabled:cursor-wait">重试</button>
        </div>
      )}
      <section aria-label="经营待办" className="grid grid-cols-4 gap-4">
        {tasks.map(({ label, value, query, to, icon: Icon, color }) => {
          const accessible = allowed(to);
          const className = "flex min-w-0 items-center gap-3 rounded-xl border border-border bg-panel p-4 shadow-sm";
          const content = <>
            <span className={`grid h-10 w-10 shrink-0 place-items-center rounded-xl ${color}`}><Icon aria-hidden size={22} strokeWidth={1.8} /></span>
            <span className="min-w-0">
              <span className="block text-[13px] text-dim">{label}</span>
              <span className="tnum mt-1 block break-all text-2xl font-semibold leading-7 tracking-tight">{query.isPending ? "…" : query.error ? "—" : value ?? "—"}</span>
            </span>
            {accessible && <ArrowUpRight aria-hidden size={16} className="ml-auto shrink-0 self-start text-dim group-hover:text-accent" />}
          </>;
          return accessible
            ? <Link to={to} key={to} className={`group transition-colors hover:border-accent/50 ${className}`}>{content}</Link>
            : <div key={to} className={className}>{content}</div>;
        })}
      </section>

      <div className="grid grid-cols-[minmax(0,1.85fr)_minmax(280px,1fr)] items-start gap-4">
        <div className="space-y-4">
          <Card title={<span className="flex items-center gap-3">销售趋势<span className="flex items-center gap-1.5 text-xs font-normal text-dim"><span className="h-2 w-2 rounded-full bg-accent" />GMV (USD)</span></span>}
            actions={<div role="group" aria-label="趋势时间范围" className="flex rounded-lg bg-surface p-1 text-xs">
              {[7, 30].map(n => (
                <button type="button" key={n} aria-pressed={days === n} onClick={() => setDays(n)}
                  className={`rounded-md px-3 py-1.5 font-medium ${days === n ? "bg-panel text-accent shadow-sm" : "text-dim hover:text-text"}`}>
                  近 {n} 日
                </button>
              ))}
            </div>}>
            {trendQuery.isPending ? <Loading /> : trendQuery.isError ? (
              <div className="flex h-36 flex-col items-center justify-center gap-3 rounded-lg bg-surface text-sm text-dim">
                <ChartNoAxesCombined aria-hidden size={32} strokeWidth={1.5} />
                尚未获取近 {days} 日的销售数据
              </div>
            ) : <TrendChart points={trendQuery.data.trend ?? []} />}
            {!ovQuery.isError && <div className="mt-4 grid grid-cols-3 divide-x divide-border border-t border-border pt-4">
              {performance.map(([label, value]) => {
                const metric = <>
                  <span className="block text-xs text-dim">{label}</span>
                  <span className="tnum mt-1 block break-all text-lg font-semibold tracking-tight">{ovQuery.isPending ? "…" : value ?? "—"}</span>
                </>;
                return allowed("/stats")
                  ? <Link key={label} to="/stats" className="pl-4 first:pl-0 hover:text-accent">{metric}</Link>
                  : <div className="pl-4 first:pl-0" key={label}>{metric}</div>;
              })}
            </div>}
          </Card>
          {ovQuery.isError && moreLinks}
        </div>

        <div className="space-y-4">
          <Card title={anomalies.length ? `需要处理 · ${anomalies.length} 项` : "需要处理"}
            actions={allowed("/exceptions") && <Link className="flex items-center gap-1 text-xs text-accent hover:underline" to="/exceptions">异常待办<ChevronRight aria-hidden size={14} /></Link>}>
            {healthQuery.isPending || commerceQuery.isPending ? <Loading /> : anomalies.length === 0 ? (
              <div className="flex items-center gap-3 rounded-lg bg-surface p-3">
                {healthQuery.isError || commerceQuery.isError
                  ? <Info aria-hidden size={22} className="shrink-0 text-dim" />
                  : <CircleCheck aria-hidden size={22} className="shrink-0 text-teal-700" />}
                <div>
                  <p className="text-sm font-medium">{!health && !commerce ? "暂时无法检查异常" : "已检查项目中暂无待办"}</p>
                  <p className="mt-1 text-xs leading-5 text-dim">仅统计已返回且有权限处理的项目。</p>
                </div>
              </div>
            ) : (
              <div className="divide-y divide-border">
                {anomalyLinks.slice(0, 3)}
                {anomalyLinks.length > 3 && <details>
                  <summary className="cursor-pointer pt-2 text-xs text-accent">其他 {anomalyLinks.length - 3} 项</summary>
                  <div className="mt-1 divide-y divide-border">{anomalyLinks.slice(3)}</div>
                </details>}
              </div>
            )}
          </Card>
          {quickActions.length > 0 && <Card title="快捷操作">
            <div className="grid grid-cols-2 gap-2">
              {quickActions.map(({ label, icon: Icon, to }) => (
                <Link key={to} to={to} className="flex flex-col items-center gap-2 rounded-lg border border-transparent bg-surface px-2 py-3 text-[13px] font-medium hover:border-accent/30 hover:text-accent">
                  <Icon aria-hidden className="text-accent" size={19} strokeWidth={1.8} />{label}
                </Link>
              ))}
            </div>
          </Card>}
        </div>
      </div>

      {!commerceQuery.isError && <Card title="店铺概况">
        {commerceQuery.isPending ? <Loading /> : (
          <dl className="grid grid-cols-6 divide-x divide-border">
            {summary.map(([label, value]) => (
              <div className="pl-5 first:pl-0" key={label}>
                <dt className="text-xs text-dim">{label}</dt>
                <dd className="tnum mt-1 break-all text-lg font-semibold">{value ?? "—"}</dd>
              </div>
            ))}
          </dl>
        )}
      </Card>}

      <div className={ovQuery.isError ? "" : "grid grid-cols-[minmax(0,1.85fr)_minmax(280px,1fr)] items-start gap-4"}>
        {!ovQuery.isError && <Card title="畅销商品 TOP 10" desc="按近 30 日 GMV 排序" className="min-w-0">
          <Table<{ name: string; sold: number; gmv_cents: number; profit_cents: number }>
            cols={[{ key: "rank", label: "#", render: (_, index) => <span className="text-dim">{index + 1}</span> }, { key: "name", label: "商品", render: (product) => <span className="font-medium">{product.name}</span> }, { key: "sold", label: "销量", render: (product) => <span className="tnum">{product.sold}</span> }, { key: "gmv", label: "GMV", render: (product) => <span className="tnum">{fmtMoney(product.gmv_cents)}</span> }, { key: "profit", label: "预估利润", render: (product) => <span className="tnum">{fmtMoney(product.profit_cents)}</span> }]}
            rows={ov?.top_products ?? []}
            loading={ovQuery.isPending}
            empty="暂无销售记录"
            rowKey={(product, index) => `${product.name}-${index}`}
          />
        </Card>}
        <div className="space-y-4">
          {!ovQuery.isError && moreLinks}
          <details className="rounded-xl border border-border bg-panel p-5 shadow-sm">
            <summary className="cursor-pointer text-sm font-semibold">渠道连接与数据状态</summary>
            <div className="mt-4 space-y-3 text-xs leading-5 text-dim">
              <Freshness generatedAt={health?.generated_at} receivedAt={healthQuery.dataUpdatedAt || undefined} failed={!!healthQuery.error} />
              {connectionsQuery.isPending ? <Loading /> : connectionsQuery.isError ? <p>渠道状态未知</p> :
                connectionsQuery.data.connections.length === 0 ? <p>尚未连接销售渠道</p> : connectionsQuery.data.connections.map(connection => (
                  <div key={connection.channel} className="flex items-center justify-between border-t border-border pt-2">
                    <span>{connection.display_name}</span><Badge tone={channelStatusTone(connection.status)}>{CHANNEL_STATUS_LABEL[connection.status] ?? connection.status}</Badge>
                  </div>
                ))}
              {allowed("/store?tab=channels") && <Link className="inline-block text-accent" to="/store?tab=channels">管理销售渠道 →</Link>}
            </div>
          </details>
        </div>
      </div>
    </div>
  );
}
