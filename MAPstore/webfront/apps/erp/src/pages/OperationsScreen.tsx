import { useEffect, useRef, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { useCommerceAuth } from "../commerceAuth";
import { erpApi, type TrendPoint } from "../api";
import { canAccessErpRoute } from "../navigation";
import "./operations-screen.css";

const count = (n?: number) => n == null ? "—" : n.toLocaleString("zh-CN");
const money = (n?: number) => n == null ? "—" : (n / 100).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 });
const channelLabels: Record<string, string> = { connected: "已验证", configured: "待验证", not_configured: "未配置", unavailable: "不可用" };
function Panel({ title, note, children, className = "" }: { title: string; note: string; children: ReactNode; className?: string }) {
  return <section className={`os-panel ${className}`}><header><h2>{title}</h2><span>{note}</span></header>{children}</section>;
}
function State({ pending, error, children }: { pending: boolean; error: boolean; children: ReactNode }) {
  if (error) return <p className="os-empty os-error" role="status">数据更新失败 · 请重试，未知不代表为零</p>;
  if (pending) return <p className="os-empty" role="status">正在获取经营数据…</p>;
  return <>{children}</>;
}
function SalesChart({ points, metric }: { points: TrendPoint[]; metric: "gmv_cents" | "orders" }) {
  const [selected, setSelected] = useState<number | null>(null);
  if (!points.length) return <p className="os-empty">所选期间暂无趋势数据</p>;
  const max = Math.max(1, ...points.map(p => p[metric]));
  const x = (i: number) => 48 + i * 800 / Math.max(1, points.length - 1);
  const y = (v: number) => 206 - v / max * 166;
  const line = points.map((p, i) => `${i ? "L" : "M"}${x(i)},${y(p[metric])}`).join(" ");
  const current = points[Math.min(selected ?? points.length - 1, points.length - 1)];
  const format = metric === "gmv_cents" ? money : count;
  return <><div className="os-chart-caption"><span>{current.date} <b>{format(current[metric])}</b></span><span>{metric === "gmv_cents" ? "GMV · 金额" : "销售件数 · 件"}</span></div><svg className="os-chart" viewBox="0 0 900 242" role="img" aria-label="每日经营趋势，下方可展开完整数据">
    <defs><linearGradient id="os-area" x1="0" y1="0" x2="0" y2="1"><stop stopColor="#61e5d1" stopOpacity=".28"/><stop offset="1" stopColor="#61e5d1" stopOpacity="0"/></linearGradient></defs>
    {[0, .5, 1].map(r => <g key={r}><line x1="48" x2="848" y1={y(r * max)} y2={y(r * max)} stroke="#25364c" strokeDasharray="3 6"/><text x="8" y={y(r * max) - 7} fill="#93a6bb" fontSize="11">{format(max * r)}</text></g>)}
    <path d={`${line} L${x(points.length - 1)},206 L48,206 Z`} fill="url(#os-area)"/><path d={line} fill="none" stroke="#61e5d1" strokeWidth="3"/>
    {points.map((p, i) => <g key={`${p.date}-${i}`}><circle cx={x(i)} cy={y(p[metric])} r={selected === i ? 6 : 3} fill="#61e5d1"/><rect x={x(i) - 800 / points.length / 2} y="20" width={800 / points.length} height="190" fill="transparent" onMouseEnter={() => setSelected(i)}><title>{p.date}：{format(p[metric])}</title></rect>{(i === 0 || i === points.length - 1 || i % Math.ceil(points.length / 7) === 0) && <text x={x(i)} y="232" textAnchor="middle" fill="#93a6bb" fontSize="11">{p.date}</text>}</g>)}
  </svg><details className="os-details"><summary>查看每日明细</summary><div className="os-table-scroll"><table><thead><tr><th>日期</th><th>GMV</th><th>销售件数</th></tr></thead><tbody>{points.map((p, i) => <tr key={`${p.date}-${i}`}><td>{p.date}</td><td>{money(p.gmv_cents)}</td><td>{count(p.orders)}</td></tr>)}</tbody></table></div></details></>;
}

export function OperationsScreen() {
  const { api, session } = useCommerceAuth();
  const [days, setDays] = useState(7);
  const [metric, setMetric] = useState<"gmv_cents" | "orders">("gmv_cents");
  const [automatic, setAutomatic] = useState(true);
  const [now, setNow] = useState(Date.now());
  const [fullscreen, setFullscreen] = useState(false);
  const [screenError, setScreenError] = useState("");
  const root = useRef<HTMLDivElement>(null);
  const options = { refetchInterval: automatic ? 60000 : false, retry: 1, staleTime: 15000 } as const;
  const key = ["erp", "operations-screen", session?.tenantId];
  const overview = useQuery({ ...options, queryKey: [...key, "overview"], queryFn: () => erpApi(api).statsOverview() });
  const commerce = useQuery({ ...options, queryKey: [...key, "commerce"], queryFn: () => erpApi(api).commerceOverview() });
  const trend = useQuery({ ...options, queryKey: [...key, "trend", days], queryFn: () => erpApi(api).statsTrend(days) });
  const health = useQuery({ ...options, queryKey: [...key, "health"], queryFn: () => erpApi(api).opsHealth() });
  const channels = useQuery({ ...options, queryKey: [...key, "channels"], queryFn: () => erpApi(api).channelConnections() });
  const queries = [overview, commerce, trend, health, channels];
  const failed = queries.filter(q => q.isError).length;
  const fetching = queries.some(q => q.isFetching);
  const received = queries.map(q => q.dataUpdatedAt).filter(Boolean);
  const oldest = received.length ? Math.min(...received) : 0;
  const stale = oldest > 0 && now - oldest > 120000;
  const ov = overview.isError ? undefined : overview.data;
  const c = commerce.isError ? undefined : commerce.data;
  const h = health.isError ? undefined : health.data;
  const checks = h?.checks;
  const allowed = (path: string) => !!session && canAccessErpRoute(path.split("?")[0], session.role, session.isPlatformAdmin);
  const drill = (path: string, label: string) => allowed(path) ? <Link to={path}>{label} ↗</Link> : <span>{label}</span>;
  const tenant = session?.tenants.find(t => t.id === session.tenantId);
  useEffect(() => { const timer = window.setInterval(() => setNow(Date.now()), 1000); return () => window.clearInterval(timer); }, []);
  useEffect(() => { const sync = () => setFullscreen(document.fullscreenElement === root.current); document.addEventListener("fullscreenchange", sync); return () => document.removeEventListener("fullscreenchange", sync); }, []);
  async function toggleFullscreen() {
    setScreenError("");
    try { if (document.fullscreenElement) await document.exitFullscreen(); else if (root.current?.requestFullscreen) await root.current.requestFullscreen(); else setScreenError("此浏览器不支持全屏，请使用浏览器全屏功能。"); }
    catch { setScreenError("无法开启全屏，请使用浏览器全屏功能。"); }
  }
  const alerts = [
    { label: "业务事件投递失败", value: checks?.outbox_failed, route: "/exceptions", level: "紧急" },
    { label: "刊登失败", value: c?.exceptions.failed_listing, route: "/stock?tab=listing", level: "紧急" },
    { label: "采集失败", value: c?.exceptions.failed_collection, route: "/stock?tab=collection", level: "关注" },
    { label: "低库存预警", value: c?.inventory.low_stock, route: "/stock?tab=inventory", level: "关注" },
    { label: "逾期采购", value: checks?.overdue_purchase_orders, route: "/sourcing?tab=purchase", level: "关注" },
    { label: "待审批事项", value: checks?.pending_approvals, route: "/exceptions", level: "待办" },
    { label: "连接器待跟进", value: checks?.follow_ups_awaiting_connector, route: "/sourcing?tab=purchase", level: "待办" },
  ].sort((a, b) => (b.value ?? -1) - (a.value ?? -1));
  const activeAlerts = alerts.filter(a => a.value != null && a.value > 0).length;
  const inventoryTotal = c ? c.inventory.available + c.inventory.reserved : 0;
  const reservedRate = inventoryTotal > 0 && c ? c.inventory.reserved / inventoryTotal * 100 : 0;
  const stages = [ { label: "待付款", value: c?.orders.awaiting_payment }, { label: "待履约", value: c?.orders.awaiting_fulfillment }, { label: "运输中", value: c?.orders.in_transit }, { label: "已完成", value: c?.orders.completed } ];
  const stageMax = Math.max(1, ...stages.map(s => s.value ?? 0));
  const top = [...(ov?.top_products ?? [])].filter(p => p.sold > 0).sort((a, b) => b.gmv_cents - a.gmv_cents).slice(0, 6);
  return <div className="operations-screen" ref={root}>
    <header className="os-header"><div className="os-brand"><span className="os-logo" aria-hidden="true">M<span>·</span></span><div><p>MAP / BUSINESS INTELLIGENCE</p><h1>经营指挥中心</h1><span>{tenant?.name ?? session?.tenantId} · 当前店铺</span></div></div><div className="os-header-right"><time dateTime={new Date(now).toISOString()}>{new Date(now).toLocaleTimeString("zh-CN", { hour12: false })}</time><span>{new Date(now).toLocaleDateString("zh-CN", { year: "numeric", month: "long", day: "numeric", weekday: "long" })}</span></div></header>
    <div className="os-toolbar"><div className={`os-status ${failed || stale ? "os-warning" : ""}`}><i/> {failed ? `${failed} 项数据源异常` : fetching ? "正在同步数据" : received.length < queries.length ? "等待数据" : stale ? "数据超过 2 分钟未更新" : "数据已同步"}<span>每 60 秒更新 · 页面隐藏时暂停</span></div><div className="os-controls"><button aria-pressed={automatic} onClick={() => setAutomatic(v => !v)}>{automatic ? "◉ 自动刷新" : "○ 已暂停"}</button><button disabled={fetching} onClick={() => { void Promise.all(queries.map(q => q.refetch())); }}>{fetching ? "同步中…" : "↻ 立即刷新"}</button><button onClick={() => void toggleFullscreen()}>{fullscreen ? "退出全屏" : "⛶ 全屏展示"}</button><Link to="/">返回工作台 ↗</Link></div></div>
    {screenError && <p role="status" className="os-notice">{screenError}</p>}
    <div className="os-kpis">{[
      { label: "30 日成交总额", value: money(ov?.gmv_cents), unit: "GMV", note: "销售金额 · 沿用统计接口口径", path: "/stats", accent: "mint" },
      { label: "30 日销售件数", value: count(ov?.sold_30d), unit: "件", note: "商品销量 · 非订单数", path: "/stats", accent: "blue" },
      { label: "30 日预估利润", value: money(ov?.profit_cents), unit: "利润", note: "销售额减采购成本 · 非净利润", path: "/stats", accent: "purple" },
      { label: "当前待履约", value: count(c?.orders.awaiting_fulfillment), unit: "单", note: "优先处理 · 打单与发货", path: "/logistics?tab=fulfillment", accent: "amber" },
    ].map((k, i) => <section className={`os-kpi os-${k.accent}`} key={k.label}><div><span>{k.label}</span><span className="os-kpi-index">0{i + 1} / {k.unit}</span></div><strong>{k.value}</strong><footer><span>{k.note}</span>{drill(k.path, "查看")}</footer></section>)}</div>
    <div className="os-grid">
      <Panel title="销售趋势" note="SALES PERFORMANCE" className="os-sales"><div className="os-chart-tools"><div className="os-segments">{([7, 14, 30] as const).map(d => <button key={d} aria-pressed={days === d} onClick={() => setDays(d)}>近 {d} 日</button>)}</div><div className="os-segments"><button aria-pressed={metric === "gmv_cents"} onClick={() => setMetric("gmv_cents")}>成交金额</button><button aria-pressed={metric === "orders"} onClick={() => setMetric("orders")}>销售件数</button></div></div><State pending={trend.isPending} error={trend.isError}><SalesChart key={`${days}-${metric}`} points={trend.data?.trend ?? []} metric={metric}/></State></Panel>
      <Panel title="风险与待办" note={commerce.isError || health.isError ? "部分数据不可用" : commerce.isPending || health.isPending ? "加载中" : `${activeAlerts} 类待处理`} className="os-alerts"><div className="os-alert-list">{alerts.map(a => <div className="os-alert" key={a.label}><span className={`os-priority ${a.value ? "os-priority-active" : ""}`}>{a.level}</span><div>{drill(a.route, a.label)}</div><strong>{count(a.value)}</strong></div>)}</div><p className="os-footnote">— 表示尚未返回；0 表示该项暂无待办。</p></Panel>
      <Panel title="订单履约态势" note="当前状态 · 非转化漏斗" className="os-fulfillment"><State pending={commerce.isPending} error={commerce.isError}><div className="os-stages">{stages.map((s, i) => <div key={s.label}><span className="os-stage-number">0{i + 1}</span><b>{count(s.value)}</b><span>{s.label}</span><div className="os-track"><i style={{ width: `${(s.value ?? 0) / stageMax * 100}%` }}/></div></div>)}</div><div className="os-panel-bottom"><span>最近订单：{c?.last_order_at ? new Date(c.last_order_at).toLocaleString("zh-CN") : "暂无记录"}</span>{drill("/orders", "订单中心")}</div></State></Panel>
      <Panel title="库存与商品" note="INVENTORY WATCH" className="os-inventory"><State pending={commerce.isPending} error={commerce.isError}><div className="os-inventory-body"><div className="os-ring" style={{ background: inventoryTotal > 0 ? `conic-gradient(#a89afa ${reservedRate}%, #60dfca ${reservedRate}% 100%)` : "#304359" }}><div><span>库存合计</span><strong>{count(c ? inventoryTotal : undefined)}</strong><small>可用 + 预占</small></div></div><div className="os-inventory-values"><p><span>可用库存</span><b>{count(c?.inventory.available)}</b></p><p><span>预占库存</span><b>{count(c?.inventory.reserved)}</b></p><p><span>在售商品</span><b>{count(c?.products.active)}</b></p></div></div><div className="os-panel-bottom"><span className="os-warning">低库存 {count(c?.inventory.low_stock)} · 待刊登 {count(ov?.pending_listing_tasks)}</span>{drill("/stock?tab=inventory", "库存管理")}</div></State></Panel>
      <Panel title="畅销商品" note="近 30 日 · 按 GMV 排序" className="os-products"><State pending={overview.isPending} error={overview.isError}>{top.length ? <div className="os-table-scroll"><table><thead><tr><th>排名 / 商品</th><th>销售件数</th><th>GMV</th><th>预估利润</th></tr></thead><tbody>{top.map((p, i) => <tr key={`${p.name}-${i}`}><td><span className={`os-rank ${i < 3 ? "os-rank-top" : ""}`}>{String(i + 1).padStart(2, "0")}</span><span title={p.name}>{p.name}</span></td><td>{count(p.sold)}</td><td className="os-text-mint">{money(p.gmv_cents)}</td><td>{money(p.profit_cents)}</td></tr>)}</tbody></table></div> : <p className="os-empty">暂无销售记录 · 产生销售后自动展示榜单</p>}</State></Panel>
      <Panel title="渠道连接" note="CHANNEL CONNECTIONS" className="os-channels"><State pending={channels.isPending} error={channels.isError}>{channels.data?.connections.length ? <div className="os-channel-list">{channels.data.connections.map(channel => <div key={channel.channel} className="os-channel"><span className="os-channel-icon">{channel.display_name.slice(0, 1)}</span><div><b>{channel.display_name}</b><small title={channel.status_reason}>{channel.last_sync_at ? `同步于 ${new Date(channel.last_sync_at).toLocaleString("zh-CN")}` : channel.status_reason || "尚无同步记录"}</small></div><span className={channel.status === "connected" ? "os-text-mint" : "os-warning"}>{channelLabels[channel.status] ?? channel.status}</span></div>)}</div> : <p className="os-empty">尚未连接销售渠道</p>}</State><div className="os-panel-bottom"><span>连接验证状态不代表实时可用率</span>{drill("/store?tab=channels", "管理")}</div></Panel>
    </div>
    <footer className="os-footer"><span>MAP ERP <b> / </b> 经营数据中心</span><span>客户端最早接收：{oldest ? new Date(oldest).toLocaleTimeString("zh-CN") : "等待数据"} · 运行检查：{h ? ({ green: "正常", warn: "需关注", critical: "严重" }[h.status] ?? h.status) : "未知"}</span></footer>
    <details className="os-definitions"><summary>数据口径与更新说明</summary><p>顶部经营指标和榜单固定为近 30 日；趋势可单独切换 7 / 14 / 30 日。销售件数采用趋势接口 orders 字段，其后端实际汇总商品数量。金额按接口分值除以 100 展示；当前统计接口未提供币种及汇率信息，跨币种核算请使用财务报表。预估利润仅扣除采购成本，不含其他费用。履约状态并非同一批订单的转化漏斗。库存合计为可用与预占之和，不表示仓库账面总量。自动刷新仅在页面可见时运行，服务端可能返回缓存；客户端接收时间不等于业务数据产生时间。</p></details>
  </div>;
}
