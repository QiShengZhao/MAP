import { useQuery } from "@tanstack/react-query";
import type { ReactNode } from "react";
import { Link } from "react-router-dom";
import { ApiClientError } from "@shop/shared";
import { useCommerceAuth as useAuth } from "../commerceAuth";
import { canAccessErpRoute, canAccessWorkspaceTab, ERP_WORKSPACE_TABS } from "../navigation";
import { erpApi, type TrendPoint } from "../api";
import { Badge, Card, Empty, ErrorBox, Loading, PageHeader, Stat, Table, fmtMoney } from "../components/ui";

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
  if (points.length === 0) return <Empty label="暂无销售趋势，产生销售记录后在此展示" />;
  const max = Math.max(...points.map((p) => p.gmv_cents), 1);
  const w = 640, h = 210, pad = 12, baseline = h - 28;
  const bw = (w - pad * 2) / points.length;
  return (
    <div className="w-full">
      <svg viewBox={`0 0 ${w} ${h}`} className="w-full" role="img" aria-label="近七日 GMV 趋势，具体数值见下方表格">
        {[0.25, 0.5, 0.75, 1].map((r) => (
          <line key={r} x1={pad} x2={w - pad} y1={baseline - (baseline - 24) * r} y2={baseline - (baseline - 24) * r} stroke="#e5e5ea" strokeWidth="1" />
        ))}
        {points.map((p, i) => {
          const bh = Math.max(((p.gmv_cents || 0) / max) * (baseline - 24), 2);
          const x = pad + i * bw + bw * 0.18;
          const y = baseline - bh;
          return (
            <g key={`${p.date}-${i}`}><title>{p.date}：{fmtMoney(p.gmv_cents)}</title>
              <rect x={x} y={y} width={bw * 0.64} height={bh} rx="3" fill={p.gmv_cents > 0 ? "#007aff" : "#e5e5ea"} />
              <text x={x + bw * 0.32} y={baseline + 18} textAnchor="middle" fontSize="10" fill="#6e6e73">{p.date}</text>
              {p.gmv_cents > 0 && <text x={x + bw * 0.32} y={y - 4} textAnchor="middle" fontSize="10" fill="#6e6e73">{(p.gmv_cents / 100).toFixed(0)}</text>}
            </g>
          );
        })}
      </svg>
      <p className="mt-1 text-center text-xs text-dim">近 7 日 GMV</p><details className="mt-3 text-xs text-dim"><summary className="cursor-pointer">查看每日数值</summary><table className="mt-2 w-full text-left"><caption className="sr-only">每日销售金额</caption><thead><tr><th>日期</th><th>销售金额</th></tr></thead><tbody>{points.map((point, index) => <tr key={`${point.date}-${index}`}><td className="py-1">{point.date}</td><td>{fmtMoney(point.gmv_cents)}</td></tr>)}</tbody></table></details>
    </div>
  );
}

function QueryState({ loading, error, children }: { loading: boolean; error: unknown; children: ReactNode }) {
  if (loading) return <Loading />;
  if (error) return <ErrorBox msg={error instanceof ApiClientError ? error.message : "API 请求失败，请重试"} />;
  return <>{children}</>;
}

function Freshness({ generatedAt, receivedAt, failed }: { generatedAt?: string; receivedAt?: number; failed: boolean }) {
  if (failed) return <span className="text-err">数据新鲜度不可用：健康检查 API 请求失败</span>;
  if (generatedAt) return <span>服务端生成：{new Date(generatedAt).toLocaleString()} · 来源：ERP API</span>;
  if (receivedAt) return <span>客户端收到：{new Date(receivedAt).toLocaleString()} · 服务端未返回生成时间</span>;
  return <span>数据新鲜度不可用：等待 ERP API 返回</span>;
}

export function DashboardPage() {
  const { api, session } = useAuth();
  const allowed = (to: string) => {
    const [route, search] = to.split("?");
    const tab = ERP_WORKSPACE_TABS[route]?.find(item => item.key === new URLSearchParams(search).get("tab"));
    return !!session && (tab ? canAccessWorkspaceTab(route, tab, session.role, session.isPlatformAdmin) : canAccessErpRoute(route, session.role, session.isPlatformAdmin));
  };
  const ovQuery = useQuery({ queryKey: ["erp", "overview"], queryFn: () => erpApi(api).statsOverview() });
  const trendQuery = useQuery({ queryKey: ["erp", "trend"], queryFn: () => erpApi(api).statsTrend(7) });
  const commerceQuery = useQuery({ queryKey: ["erp", "commerce-overview"], queryFn: () => erpApi(api).commerceOverview() });
  const connectionsQuery = useQuery({ queryKey: ["erp", "channel-connections"], queryFn: () => erpApi(api).channelConnections() });
  const healthQuery = useQuery({ queryKey: ["erp", "ops-health"], queryFn: () => erpApi(api).opsHealth() });
  const ov = ovQuery.data;
  const commerce = commerceQuery.data;
  const health = healthQuery.data;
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
  const quickActions = [
    { label: "处理待发货", note: "进入打单与履约", to: "/logistics?tab=fulfillment", icon: "⇢" },
    { label: "导入商品", note: "迁移第三方平台数据", to: "/stock?tab=migration", icon: "⇄" },
    { label: "生成外贸单据", note: "九类单据统一处理", to: "/logistics?tab=documents", icon: "▤" },
    { label: "检查支付配置", note: "渠道与结算状态", to: "/store?tab=settlement", icon: "◇" },
  ].filter(action => allowed(action.to));

  return (
    <div className="space-y-4">
      <PageHeader title="经营工作台" desc="当前工作空间 · 先处理待办，再查看经营表现" actions={<div className="flex gap-2"><Link className="rounded-md bg-accent px-3 py-1.5 text-xs text-white" to="/screen">打开经营大屏 ↗</Link><Link className="rounded-md border border-border px-3 py-1.5 text-xs text-dim hover:border-accent hover:text-accent" to="/stats">查看完整分析</Link></div>} />

      <div className="grid grid-cols-4 gap-3">
        <Stat label="待发货订单" value={commerceQuery.isPending ? "…" : commerceQuery.error ? "—" : commerce?.orders.awaiting_fulfillment ?? "—"} sub="当前待履约 · 点击处理" to={allowed("/logistics") ? "/logistics?tab=fulfillment" : undefined} />
        <Stat label="低库存预警" value={commerceQuery.isPending ? "…" : commerceQuery.error ? "—" : commerce?.inventory.low_stock ?? "—"} sub="需要检查并安排补货" to={allowed("/stock") ? "/stock?tab=inventory" : undefined} />
        <Stat label="待处理上架" value={ovQuery.isPending ? "…" : ovQuery.error ? "—" : ov?.pending_listing_tasks ?? "—"} sub="商品已准备，等待发布" to={allowed("/stock") ? "/stock?tab=listing" : undefined} />
        <Stat label="运输中订单" value={commerceQuery.isPending ? "…" : commerceQuery.error ? "—" : commerce?.orders.in_transit ?? "—"} sub="跟踪包裹与配送进度" to={allowed("/logistics") ? "/logistics?tab=monitor" : undefined} />
      </div>
      {(commerceQuery.error || ovQuery.error) && <ErrorBox msg="部分经营数据暂未加载成功，— 表示未知，不代表没有待办。请刷新重试。" />}
      {quickActions.length > 0 && <div className="grid grid-cols-4 gap-3">{quickActions.map(action => <Link key={action.to} to={action.to} className="rounded-xl border border-border bg-panel px-4 py-3 hover:border-accent"><b className="text-sm">{action.label} →</b><p className="mt-1 text-xs text-dim">{action.note}</p></Link>)}</div>}

      <Card title="需要处理" desc="显示当前可处理的异常，点击进入对应工作区">
        <QueryState loading={healthQuery.isPending || commerceQuery.isPending} error={healthQuery.error || commerceQuery.error}>
          {anomalies.length === 0 ? <p className="rounded-lg bg-surface px-4 py-3 text-sm text-dim">已返回的检查中没有可处理异常。未返回的数据不计为正常。</p> : (
            <div className="grid gap-2 sm:grid-cols-2 lg:grid-cols-4">
              {anomalies.map((item) => <Link key={item.label} to={item.to} className="flex items-center justify-between rounded-lg border border-border bg-surface px-3 py-3 hover:border-accent"><span className="text-sm">{item.label}</span><Badge tone={item.tone}>{item.count}</Badge></Link>)}
            </div>
          )}
        </QueryState>
      </Card>

      <div className="grid grid-cols-3 gap-3">
        <Stat label="30 日销量" value={ovQuery.isPending ? "…" : ovQuery.error ? "—" : ov?.sold_30d ?? "—"} sub="近 30 日 · 当前工作空间" to="/stats" />
        <Stat label="30 日 GMV" value={ovQuery.isPending ? "…" : ovQuery.error ? "—" : ov ? fmtMoney(ov.gmv_cents) : "—"} sub="近 30 日 · 当前工作空间" to="/stats" />
        <Stat label="30 日预估利润" value={ovQuery.isPending ? "…" : ovQuery.error ? "—" : ov ? fmtMoney(ov.profit_cents) : "—"} sub="近 30 日 · 当前工作空间" to="/stats" />
      </div>

      <Card title="店铺概况" desc="当前工作空间的商品与订单概况">
        <QueryState loading={commerceQuery.isPending} error={commerceQuery.error}>
          <div className="grid grid-cols-2 gap-4 text-sm md:grid-cols-3 xl:grid-cols-6">
            <div><p className="text-dim">在售商品</p><p className="mt-1 text-lg font-semibold">{commerce?.products.active ?? "—"}</p></div>
            <div><p className="text-dim">可用库存</p><p className="mt-1 text-lg font-semibold">{commerce?.inventory.available ?? "—"}</p></div>
            <div><p className="text-dim">预占库存</p><p className="mt-1 text-lg font-semibold text-accent">{commerce?.inventory.reserved ?? "—"}</p></div>
            <div><p className="text-dim">待履约</p><p className="mt-1 text-lg font-semibold">{commerce?.orders.awaiting_fulfillment ?? "—"}</p></div>
            <div><p className="text-dim">运输中</p><p className="mt-1 text-lg font-semibold">{commerce?.orders.in_transit ?? "—"}</p></div>
            <div><p className="text-dim">异常任务</p><p className="mt-1 text-lg font-semibold text-err">{commerce ? commerce.exceptions.failed_listing + commerce.exceptions.failed_collection : "—"}</p></div>
          </div>
        </QueryState>
      </Card>

      <div className="grid gap-4 lg:grid-cols-2">
        <Card title="销售趋势" desc="最近 7 日 · 有销售记录后展示趋势">
          <QueryState loading={trendQuery.isPending} error={trendQuery.error}><TrendChart points={trendQuery.data?.trend ?? []} /></QueryState>
        </Card>
        <Card title="更多经营入口" desc="按现有权限进入业务页面">
          <div className="grid grid-cols-2 gap-2">{[["补货建议", "/sourcing?tab=purchase"], ["刊登上货", "/stock?tab=listing"], ["数据采集", "/stock?tab=collection"], ["库存预警", "/stock?tab=inventory"], ["商品管理", "/stock?tab=products"], ["智能问数", "/stats"]].filter(([, to]) => allowed(to)).map(([label, to]) => <Link key={to} to={to} className="rounded-lg border border-border bg-surface px-4 py-3 text-sm transition hover:border-accent">{label}</Link>)}</div>
        </Card>
      </div>

      <Card title="畅销商品 TOP 10" desc="近 30 日商品销售表现">
        <Table<{ name: string; sold: number; gmv_cents: number; profit_cents: number }>
          cols={[{ key: "rank", label: "#", render: (_, index) => <span className="text-dim">{index + 1}</span> }, { key: "name", label: "商品", render: (product) => <span className="font-medium">{product.name}</span> }, { key: "sold", label: "销量", render: (product) => <span className="tnum">{product.sold}</span> }, { key: "gmv", label: "GMV", render: (product) => <span className="tnum">{fmtMoney(product.gmv_cents)}</span> }, { key: "profit", label: "预估利润", render: (product) => <span className="tnum">{fmtMoney(product.profit_cents)}</span> }]}
          rows={ov?.top_products ?? []}
          loading={ovQuery.isPending}
          error={ovQuery.error ? "经营总览 API 请求失败" : null}
          empty={ovQuery.error ? "经营总览 API 失败，无法展示榜单" : "暂无销售记录"}
          rowKey={(product, index) => `${product.name}-${index}`}
        />
      </Card>
      <details className="rounded-xl border border-border bg-panel p-4"><summary className="cursor-pointer text-sm font-medium">渠道连接与数据状态</summary><div className="mt-4 space-y-3 text-xs text-dim"><Freshness generatedAt={health?.generated_at} receivedAt={healthQuery.dataUpdatedAt || undefined} failed={!!healthQuery.error} /><QueryState loading={connectionsQuery.isPending} error={connectionsQuery.error}>{(connectionsQuery.data?.connections ?? []).length === 0 ? <p>尚未连接销售渠道</p> : connectionsQuery.data?.connections.map(connection => <div key={connection.channel} className="flex justify-between border-t border-border py-2"><span>{connection.display_name}</span><Badge tone={channelStatusTone(connection.status)}>{CHANNEL_STATUS_LABEL[connection.status] ?? connection.status}</Badge></div>)}</QueryState>{allowed("/store") && <Link className="inline-block text-accent" to="/store?tab=channels">管理销售渠道 →</Link>}</div></details>
    </div>
  );
}
