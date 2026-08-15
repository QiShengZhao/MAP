import { useState } from "react";
import { NavLink, Outlet, useLocation } from "react-router-dom";
import { useAuth } from "@map/shared";

const NAV = [
  { to: "/", key: "总览", end: true, icon: "📊" },
  { to: "/sourcing", key: "货源", icon: "🏭" },
  { to: "/stock", key: "库存", icon: "🏬" },
  { to: "/store", key: "商铺", icon: "🏪" },
  { to: "/apac-setup", key: "亚太一键配置", icon: "🌏" },
  { to: "/apac-payments", key: "亚太支付", icon: "💳" },
  { to: "/integrations", key: "开放 API / Webhook", icon: "🔗" },
  { to: "/order-operations", key: "订单操作", icon: "🧾" },
  { to: "/warehouse-routing", key: "分仓路由", icon: "🗺️" },
  { to: "/inventory-integrity", key: "库存完整性", icon: "📦" },
  { to: "/data-transfer", key: "数据迁移", icon: "⇄" },
  { to: "/notifications", key: "通知中心", icon: "🔔" },
  { to: "/members", key: "会员", icon: "💎" },
  { to: "/b2b", key: "B2B 批发", icon: "🤝" },
  { to: "/logistics", key: "物流", icon: "🚚" },
  { to: "/customers", key: "客户管理", icon: "👥" },
  { to: "/stats", key: "数据统计", icon: "📈" },
  { to: "/agent", key: "Agent 工作台", icon: "🤖" },
];

const TITLES: Record<string, string> = Object.fromEntries(NAV.map((n) => [n.to, n.key]));

export function Layout() {
  const { session, isPlatformAdmin, logout } = useAuth();
  const { pathname } = useLocation();
  const [collapsed, setCollapsed] = useState(
    () => localStorage.getItem("erp.sidebar.collapsed") === "1",
  );

  const toggle = () => {
    setCollapsed((c) => {
      localStorage.setItem("erp.sidebar.collapsed", c ? "0" : "1");
      return !c;
    });
  };

  const title = TITLES[pathname] ?? "工作台";

  return (
    <div className="flex h-full">
      {/* 左侧极窄边栏：220px 文字模式 ↔ 56px 图标模式 */}
      <aside
        className={`flex shrink-0 flex-col border-r border-border bg-panel transition-[width] duration-200 ${
          collapsed ? "w-14" : "w-[220px]"
        }`}
      >
        <div className={`flex h-12 items-center ${collapsed ? "justify-center px-0" : "gap-2 px-4"}`}>
          <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md bg-accent text-sm font-bold text-white">
            E
          </span>
          {!collapsed && (
            <div className="min-w-0">
              <b className="block truncate text-[15px]">MAP · ERP</b>
              <small className="block truncate text-dim">一站式跨境运营</small>
            </div>
          )}
        </div>
        <nav className="flex flex-1 flex-col gap-0.5 overflow-y-auto px-2 py-2">
          {NAV.map((n) => (
            <NavLink
              key={n.to}
              to={n.to}
              end={n.end}
              title={collapsed ? n.key : undefined}
              className={({ isActive }) =>
                `flex items-center gap-2.5 rounded-md px-2.5 py-[7px] text-[13px] transition-colors ${
                  collapsed ? "justify-center" : ""
                } ${
                  isActive
                    ? "bg-accent/10 font-medium text-accent"
                    : "text-dim hover:bg-surface hover:text-text"
                }`
              }
            >
              <span className="text-base leading-none">{n.icon}</span>
              {!collapsed && <span className="truncate">{n.key}</span>}
            </NavLink>
          ))}
        </nav>
        {!collapsed && (
          <div className="truncate border-t border-border px-4 py-2 text-xs text-dim">
            {session?.userEmail}
          </div>
        )}
      </aside>

      {/* 主内容区：固定毛玻璃顶栏 + 独立滚动 */}
      <div className="flex min-w-0 flex-1 flex-col">
        <header className="sticky top-0 z-30 flex h-12 shrink-0 items-center gap-3 border-b border-border/70 bg-white/70 px-4 backdrop-blur-[40px]">
          <button
            onClick={toggle}
            title={collapsed ? "展开侧边栏" : "收起侧边栏"}
            className="flex h-7 w-7 items-center justify-center rounded-md text-dim transition-colors hover:bg-surface hover:text-text"
          >
            <svg width="14" height="14" viewBox="0 0 14 14" fill="none" aria-hidden>
              <path
                d={collapsed ? "M2 3h10M2 7h10M2 11h10" : "M2 3h10M2 7h6M2 11h10"}
                stroke="currentColor"
                strokeWidth="1.5"
                strokeLinecap="round"
              />
            </svg>
          </button>
          <h1 className="text-[13px] font-medium text-text">{title}</h1>
          <div className="ml-auto flex items-center gap-3">
            {isPlatformAdmin && (
              <span className="rounded-full bg-accent/15 px-2 py-0.5 text-xs text-accent">
                平台账号
              </span>
            )}
            {!collapsed && (
              <span className="hidden text-xs text-dim sm:inline">{session?.userEmail}</span>
            )}
            <button
              onClick={logout}
              className="rounded-md border border-border bg-panel px-2.5 py-1 text-xs text-dim transition-colors hover:text-text"
            >
              退出登录
            </button>
          </div>
        </header>
        <main className="min-w-0 flex-1 overflow-y-auto">
          <div className="p-6">
            <Outlet />
          </div>
        </main>
      </div>
    </div>
  );
}
