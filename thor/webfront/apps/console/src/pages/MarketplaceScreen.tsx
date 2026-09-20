import { useEffect, useRef, useState, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link } from "react-router-dom";
import { useAuth } from "@thor/shared";
import "./marketplace-screen.css";

type TenantRow = { tenant_id: string; tenant_name?: string; shop_status?: string; low_stock?: number };
type Point = { date: string; orders: number; gmv_cents: number };
type Overview = { users?: number; disabled_users?: number; shop?: { gmv_cents?: number; orders_today?: number; pending_ship?: number; open_refunds?: number; low_stock?: number; trend?: Point[]; funnel?: Record<string, number>; by_tenant?: TenantRow[] } };
const n = (v?: number) => typeof v === "number" && Number.isFinite(v) ? v.toLocaleString("zh-CN") : "—";
const amount = (v?: number) => typeof v === "number" && Number.isFinite(v) ? (v / 100).toLocaleString("zh-CN", { minimumFractionDigits: 2, maximumFractionDigits: 2 }) : "—";
const statuses: Record<string, string> = { apply: "待审核", approved: "已批准", active: "营业中", suspended: "已暂停", rejected: "已驳回" };
function Panel({ title, note, children, wide = false }: { title: string; note: string; children: ReactNode; wide?: boolean }) {
  return <section className={`ms-panel ${wide ? "ms-wide" : ""}`}><header><h2>{title}</h2><span>{note}</span></header>{children}</section>;
}
function State({ pending, error, children }: { pending: boolean; error: boolean; children: ReactNode }) {
  return pending ? <p className="ms-empty" role="status">正在读取平台数据…</p> : error ? <p className="ms-empty ms-error" role="status">数据源暂不可用 · 请刷新重试</p> : <>{children}</>;
}
function Trend({ points, metric }: { points: Point[]; metric: "orders" | "gmv_cents" }) {
  const [index, setIndex] = useState<number | null>(null);
  if (!points.length) return <p className="ms-empty">暂无近七日趋势</p>;
  const max = Math.max(1, ...points.map(p => p[metric]));
  const format = metric === "orders" ? n : amount;
  const x = (i: number) => 75 + i * 810 / Math.max(1, points.length - 1);
  const y = (v: number) => 190 - v / max * 140;
  const line = points.map((p, i) => `${i ? "L" : "M"}${x(i)},${y(p[metric])}`).join(" ");
  const current = points[Math.min(index ?? points.length - 1, points.length - 1)];
  return <><div className="ms-chart-caption"><span>{current.date} <b>{format(current[metric])}</b></span><span>{metric === "orders" ? "已付款订单 · 单" : "成交金额 · 未换汇合计"}</span></div><svg className="ms-chart" viewBox="0 0 950 225" role="img" aria-label="近七日交易趋势，可展开每日明细">
    <defs><linearGradient id="ms-area" x1="0" y1="0" x2="0" y2="1"><stop stopColor="#84b7ff" stopOpacity=".32"/><stop offset="1" stopColor="#84b7ff" stopOpacity="0"/></linearGradient></defs>
    {[0, .5, 1].map(r => <g key={r}><line x1="75" x2="885" y1={y(r*max)} y2={y(r*max)} stroke="#2b3b53" strokeDasharray="4 6"/><text x="8" y={y(r*max)-8} fill="#a0afc5" fontSize="11">{format(metric === "orders" ? Math.round(r*max) : r*max)}</text></g>)}
    <path d={`${line} L${x(points.length-1)},190 L75,190 Z`} fill="url(#ms-area)"/><path d={line} fill="none" stroke="#88b9ff" strokeWidth="3"/>
    {points.map((p,i) => <g key={`${p.date}-${i}`}><circle cx={x(i)} cy={y(p[metric])} r={index === i ? 6 : 3} fill="#a3caff"/><rect x={x(i)-40} y="20" width="80" height="180" fill="transparent" onMouseEnter={() => setIndex(i)}><title>{p.date}：{format(p[metric])}</title></rect><text x={x(i)} y="217" textAnchor="middle" fill="#a0afc5" fontSize="11">{p.date}</text></g>)}
  </svg><details className="ms-details"><summary>每日明细</summary><div className="ms-scroll"><table><thead><tr><th>日期</th><th>已付款订单</th><th>金额（未换汇）</th></tr></thead><tbody>{points.map((p,i) => <tr key={`${p.date}-${i}`}><td>{p.date}</td><td>{n(p.orders)}</td><td>{amount(p.gmv_cents)}</td></tr>)}</tbody></table></div></details></>;
}

export function MarketplaceScreen() {
  const { admin, session } = useAuth();
  const [auto, setAuto] = useState(true);
  const [metric, setMetric] = useState<"orders" | "gmv_cents">("orders");
  const [keyword, setKeyword] = useState("");
  const [shopStatus, setShopStatus] = useState("");
  const [now, setNow] = useState(Date.now());
  const [fullscreen, setFullscreen] = useState(false);
  const [error, setError] = useState("");
  const root = useRef<HTMLDivElement>(null);
  const prefix = ["admin", "marketplace-screen", session?.tenantId];
  const options = { refetchInterval: auto ? 60000 : false, staleTime: 15000, retry: 1 } as const;
  const overview = useQuery({ ...options, queryKey: [...prefix, "overview"], queryFn: async () => await admin.platformOverview({ by_tenant: 1 }) as Overview });
  const payouts = useQuery({ ...options, queryKey: [...prefix, "payouts"], queryFn: () => admin.listPayouts({ status: "requested", page_size: 200 }) });
  const applications = useQuery({ ...options, queryKey: [...prefix, "applications"], queryFn: () => admin.listAdminShops({ status: "apply", page_size: 1 }) });
  const payments = useQuery({ ...options, queryKey: [...prefix, "payments"], queryFn: () => admin.listPaymentChannels() });
  const queries = [overview, payouts, applications, payments];
  const failures = queries.filter(q => q.isError).length;
  const busy = queries.some(q => q.isFetching);
  const times = queries.map(q => q.dataUpdatedAt).filter(Boolean);
  const oldest = times.length ? Math.min(...times) : 0;
  const stale = oldest > 0 && now - oldest > 120000;
  const data = overview.isError ? undefined : overview.data;
  const shop = data?.shop;
  const merchants = Array.isArray(shop?.by_tenant) ? shop.by_tenant : [];
  const rows = merchants.filter(row => (!shopStatus || row.shop_status === shopStatus) && `${row.tenant_name ?? ""} ${row.tenant_id}`.toLocaleLowerCase().includes(keyword.trim().toLocaleLowerCase())).sort((a,b) => (b.low_stock ?? -1) - (a.low_stock ?? -1));
  const pendingPayouts = payouts.isError ? undefined : payouts.data?.total ?? payouts.data?.payouts?.length;
  const payoutLimited = !payouts.isError && payouts.data?.total == null && (payouts.data?.payouts?.length ?? 0) >= 200;
  const pendingApplications = applications.isError ? undefined : applications.data?.total;
  const channelRows = payments.isError ? [] : payments.data?.channels ?? [];
  const actions = [
    { label: "待发货订单", value: shop?.pending_ship, note: "已支付 / 部分发货", to: "/commerce/orders" },
    { label: "待处理退款", value: shop?.open_refunds, note: "待审核退款申请", to: "/commerce/orders" },
    { label: "低库存提醒", value: shop?.low_stock, note: "商品 / 活跃 SKU", to: "/shops" },
    { label: "待审核店铺", value: pendingApplications, note: "商家入驻审核", to: "/shops" },
    { label: "待处理提现", value: pendingPayouts, note: payoutLimited ? "至少 200 笔 · 列表已达上限" : "待处理申请笔数 · 非金额", to: "/payouts" },
  ];
  const funnel = [["product_view", "商品浏览"], ["add_to_cart", "加入购物车"], ["begin_checkout", "发起结账"], ["payment_redirect", "支付跳转"], ["payment_success", "支付成功"]];
  const funnelMax = Math.max(1, ...funnel.map(([key]) => shop?.funnel?.[key] ?? 0));
  useEffect(() => { const id = window.setInterval(() => setNow(Date.now()), 1000); return () => clearInterval(id); }, []);
  useEffect(() => { const sync = () => setFullscreen(document.fullscreenElement === root.current); document.addEventListener("fullscreenchange", sync); return () => document.removeEventListener("fullscreenchange", sync); }, []);
  async function toggleFullscreen() {
    setError("");
    try { if (document.fullscreenElement) await document.exitFullscreen(); else if (root.current?.requestFullscreen) await root.current.requestFullscreen(); else setError("浏览器暂不支持全屏，可使用浏览器全屏功能。"); }
    catch { setError("全屏请求未成功，可使用浏览器全屏功能。"); }
  }
  return <div className="marketplace-screen" ref={root}>
    <header className="ms-header"><div className="ms-brand"><span className="ms-logo">M<span>·</span></span><div><p>MAP / MARKETPLACE COMMAND CENTER</p><h1>全商城经营指挥中心</h1><span>平台管理员 · 全店铺视角 · 一期</span></div></div><div className="ms-clock"><time dateTime={new Date(now).toISOString()}>{new Date(now).toLocaleTimeString("zh-CN", { hour12: false })}</time><span>{new Date(now).toLocaleDateString("zh-CN", { dateStyle: "full" })}</span></div></header>
    <div className="ms-toolbar"><div className={`ms-sync ${failures || stale ? "ms-warn" : ""}`}><i/>{failures ? `${failures} 项数据源异常` : busy ? "正在同步全商城数据" : stale ? "数据超过 2 分钟未更新" : times.length < queries.length ? "等待数据" : "数据已同步"}<span>60 秒自动刷新 · 隐藏时暂停</span></div><div className="ms-controls"><button aria-pressed={auto} onClick={() => setAuto(v => !v)}>{auto ? "◉ 自动刷新" : "○ 已暂停"}</button><button disabled={busy} onClick={() => void Promise.all(queries.map(q => q.refetch()))}>{busy ? "同步中…" : "↻ 立即刷新"}</button><button onClick={() => void toggleFullscreen()}>{fullscreen ? "退出全屏" : "⛶ 全屏展示"}</button><Link to="/">返回平台总览 ↗</Link></div></div>
    {error && <p className="ms-error" role="status">{error}</p>}
    <div className="ms-kpis">{[
      { label: "累计成交金额", value: amount(shop?.gmv_cents), note: "未换汇合计 · 非统一币种收入", accent: "blue" },
      { label: "今日订单", value: n(shop?.orders_today), note: "UTC 今日 · 排除取消 / 测试订单", accent: "mint" },
      { label: "已登记店铺", value: n(shop?.by_tenant ? merchants.length : undefined), note: "平台店铺记录 · 全部状态", accent: "purple" },
      { label: "平台注册用户", value: n(data?.users), note: `其中已禁用 ${n(data?.disabled_users)} 人`, accent: "amber" },
    ].map((k,i) => <section key={k.label} className={`ms-kpi ms-${k.accent}`}><div><span>{k.label}</span><small>0{i+1}</small></div><strong>{k.value}</strong><footer>{k.note}</footer></section>)}</div>
    <div className="ms-grid">
      <Panel title="全商城交易趋势" note="近 7 日 · UTC · 按订单创建日" wide><div className="ms-chart-tools"><span>已付款订单，排除测试订单</span><div className="ms-segments"><button aria-pressed={metric === "orders"} onClick={() => setMetric("orders")}>订单数</button><button aria-pressed={metric === "gmv_cents"} onClick={() => setMetric("gmv_cents")}>成交金额</button></div></div><State pending={overview.isPending} error={overview.isError}><Trend points={Array.isArray(shop?.trend) ? shop.trend : []} metric={metric}/></State></Panel>
      <Panel title="平台待办雷达" note="当前积压 · 点击处理"><div className="ms-alerts">{actions.map((a,i) => <Link key={a.label} to={a.to} className="ms-alert"><span className={`ms-alert-id ${a.value ? "ms-warn" : ""}`}>0{i+1}</span><div><b>{a.label}</b><small>{a.note}</small></div><strong>{a.to === "/payouts" && payoutLimited ? "≥" : ""}{n(a.value)}</strong><span>↗</span></Link>)}</div><p className="ms-note">— 为未知，0 为无待办；各类待办不可相加。</p></Panel>
      <Panel title="购物行为观察" note="近 7 日 · 上报事件次数" wide><div className="ms-funnel">{funnel.map(([key,label],i) => <div key={key}><span>0{i+1} / {label}</span><strong>{n(shop?.funnel?.[key])}</strong><div className="ms-track"><i style={{ width: `${(shop?.funnel?.[key] ?? 0) / funnelMax * 100}%` }}/></div></div>)}</div><div className="ms-bottom"><span>事件含重复上报，非独立访客或订单转化率</span><span className="ms-warn">支付失败事件 {n(shop?.funnel?.payment_fail)}</span></div></Panel>
      <Panel title="店铺经营状态" note="所有已登记店铺"><div className="ms-shop-states">{Object.entries(statuses).map(([key,label]) => <button key={key} aria-pressed={shopStatus === key} onClick={() => setShopStatus(s => s === key ? "" : key)}><span>{label}</span><b>{n(shop?.by_tenant ? merchants.filter(m => m.shop_status === key).length : undefined)}</b></button>)}</div><div className="ms-bottom"><span>点击状态筛选下方店铺清单</span><Link to="/shops">管理店铺 ↗</Link></div></Panel>
      <Panel title="店铺库存监控" note="低库存优先 · 非销售归属排名" wide><div className="ms-shop-tools"><label>查找店铺 <input aria-label="查找店铺" placeholder="店铺名称或 ID" value={keyword} onChange={e => setKeyword(e.target.value)}/></label><span>{shopStatus ? statuses[shopStatus] : "全部状态"} · {rows.length} 家</span>{(keyword || shopStatus) && <button onClick={() => { setKeyword(""); setShopStatus(""); }}>清除筛选</button>}</div><State pending={overview.isPending} error={overview.isError}><div className="ms-scroll"><table><thead><tr><th>店铺</th><th>经营状态</th><th>低库存商品 / SKU</th><th>操作</th></tr></thead><tbody>{rows.map(row => <tr key={row.tenant_id}><td><span className="ms-shop-name" title={row.tenant_name ?? row.tenant_id}>{row.tenant_name ?? row.tenant_id}</span></td><td>{statuses[row.shop_status ?? ""] ?? row.shop_status ?? "—"}</td><td className={row.low_stock ? "ms-warn" : ""}>{n(row.low_stock)}</td><td><Link to="/shops">查看店铺 ↗</Link></td></tr>)}</tbody></table>{!rows.length && <p className="ms-empty">{keyword || shopStatus ? "没有符合筛选条件的店铺" : "暂无店铺记录"}</p>}</div></State></Panel>
      <Panel title="支付通道配置" note="配置状态 · 非支付可用性"><State pending={payments.isPending} error={payments.isError}><div className="ms-channel-list">{channelRows.map(channel => <div className="ms-channel" key={channel.id || channel.provider}><span className="ms-channel-icon">{channel.display_name.slice(0,1)}</span><div><b>{channel.display_name || channel.provider}</b><small>{channel.currencies.length ? channel.currencies.join(" / ") : "未配置币种"}</small></div><span className={channel.enabled && channel.has_secret ? "ms-mint-text" : "ms-warn"}>{!channel.enabled ? "已停用" : !channel.has_secret ? "缺少密钥" : "已启用"}</span></div>)}{!channelRows.length && <p className="ms-empty">暂无支付通道</p>}</div></State><div className="ms-bottom"><span>密钥保护：{payments.isError || !payments.data ? "未知" : payments.data.secret_box_configured ? "已配置" : "未配置"}</span><Link to="/payments">配置管理 ↗</Link></div></Panel>
    </div>
    <footer className="ms-footer"><span>MAP ADMIN / 全商城经营监管</span><span>最早客户端接收：{oldest ? new Date(oldest).toLocaleTimeString("zh-CN") : "等待数据"} · 只读汇总</span></footer>
    <details className="ms-definitions"><summary>统计口径与一期范围</summary><p>本页汇总平台内全部店铺。累计成交金额采用已付款状态订单金额，排除测试订单，未进行币种转换，不能视为统一币种收入或利润；不展示跨币种客单价。今日订单为 UTC 当日创建且未取消的非测试订单，七日趋势为已付款订单按创建日归集。购物行为为事件次数，含重复与上报口径差异，不等于独立访客或支付成功率。店铺库存基于商品与活跃 SKU 的安全库存阈值；清单不将买家订单租户误当作卖家销售归属。退款和提现沿用各自申请接口口径；旧版提现接口仅返回最近 200 条，达到上限时显示 ≥200，不冒充精确总数。用户数为平台注册用户，非商城独立买家。支付通道只显示配置，不代表实时探测。自动刷新可能读到服务端缓存，客户端接收时间不等于业务发生时间。一期提供经营监管与现有业务入口；数据缺失或请求失败显示未知。</p></details>
  </div>;
}
