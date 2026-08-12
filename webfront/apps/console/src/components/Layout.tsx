import { useState } from "react";
import { NavLink, Outlet, useLocation } from "react-router-dom";
import { useAuth, useI18n } from "@map/shared";

const NAV = [
  { to: "/", key: "nav_overview", end: true, icon: "📊" },
  { to: "/runs", key: "nav_runs", icon: "🏃" },
  { to: "/workflows", key: "nav_workflows", icon: "🧩" },
  { to: "/workflow-runs", key: "nav_workflow_runs", icon: "📋" },
  { to: "/mcp", key: "nav_mcp", icon: "🔌" },
  { to: "/members", key: "nav_members", icon: "👥" },
  { to: "/risk", key: "nav_risk", icon: "🛡️" },
  { to: "/billing", key: "nav_billing", icon: "💳" },
  { to: "/sandboxes", key: "nav_sandboxes", icon: "🖥️" },
  { to: "/config", key: "nav_config", icon: "⚙️" },
  { to: "/shops", key: "nav_shops", icon: "🏪" },
  { to: "/payouts", key: "nav_payouts", icon: "💰" },
  { to: "/commerce/products", key: "nav_commerce_products", icon: "📦" },
  { to: "/commerce/categories", key: "nav_commerce_categories", icon: "🗂️" },
  { to: "/commerce/orders", key: "nav_commerce_orders", icon: "🧾" },
  { to: "/commerce/coupons", key: "nav_commerce_coupons", icon: "🎟️" },
  { to: "/commerce/blog", key: "nav_commerce_blog", icon: "📰" },
  { to: "/commerce/content", key: "nav_commerce_content", icon: "📣" },
];

const TITLES: Record<string, string> = Object.fromEntries(NAV.map((n) => [n.to, n.key]));

export function Layout() {
  const { session, isPlatformAdmin, logout } = useAuth();
  const { locale, setLocale, t } = useI18n();
  const { pathname } = useLocation();
  const [collapsed, setCollapsed] = useState(
    () => localStorage.getItem("console.sidebar.collapsed") === "1",
  );

  const toggle = () => {
    setCollapsed((c) => {
      localStorage.setItem("console.sidebar.collapsed", c ? "0" : "1");
      return !c;
    });
  };

  const titleKey = TITLES[pathname] ?? "console_title";
  const tenant = session?.tenants.find((x) => x.id === session.tenantId);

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
            M
          </span>
          {!collapsed && (
            <div className="min-w-0">
              <b className="block truncate text-[15px]">MAP</b>
              <small className="block truncate text-dim">{t("console_title")}</small>
            </div>
          )}
        </div>
        <nav className="flex flex-1 flex-col gap-0.5 overflow-y-auto px-2 py-2">
          {NAV.map((n) => (
            <NavLink
              key={n.to}
              to={n.to}
              end={n.end}
              title={collapsed ? t(n.key) : undefined}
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
              {!collapsed && <span className="truncate">{t(n.key)}</span>}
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
                d="M1 2.5h12M1 7h12M1 11.5h12"
                stroke="currentColor"
                strokeWidth="1.4"
                strokeLinecap="round"
              />
            </svg>
          </button>
          <b className="truncate text-[15px] font-semibold">{t(titleKey)}</b>
          {isPlatformAdmin && (
            <span className="rounded-full border border-purple/40 px-2 py-0.5 text-[11px] text-purple">
              平台管理员
            </span>
          )}
          <div className="flex-1" />
          <button
            onClick={() => setLocale(locale === "zh-CN" ? "en-US" : "zh-CN")}
            className="rounded-md border border-border px-2 py-1 text-xs text-dim transition-colors hover:bg-surface hover:text-text"
          >
            {t("language")}
          </button>
          {tenant && <span className="hidden text-sm text-text sm:block">{tenant.name}</span>}
          <span className="hidden text-sm text-dim md:block">{session?.userEmail}</span>
          <button
            onClick={logout}
            title="退出登录"
            className="rounded-md border border-border px-2 py-1 text-xs text-dim transition-colors hover:bg-surface hover:text-text"
          >
            {t("logout")}
          </button>
        </header>
        <main className="min-h-0 flex-1 overflow-hidden">
          <Outlet />
        </main>
      </div>
    </div>
  );
}
