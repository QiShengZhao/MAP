import { NavLink, Outlet } from "react-router-dom";
import { useAuth, useI18n } from "@map/shared";

const NAV = [
  { to: "/", key: "nav_overview", end: true },
  { to: "/runs", key: "nav_runs" },
  { to: "/workflows", key: "nav_workflows" },
  { to: "/workflow-runs", key: "nav_workflow_runs" },
  { to: "/mcp", key: "nav_mcp" },
  { to: "/members", key: "nav_members" },
  { to: "/risk", key: "nav_risk" },
  { to: "/billing", key: "nav_billing" },
  { to: "/sandboxes", key: "nav_sandboxes" },
  { to: "/config", key: "nav_config" },
  { to: "/shops", key: "nav_shops" },
  { to: "/payouts", key: "nav_payouts" },
];

function Header() {
  const { session, isPlatformAdmin, logout } = useAuth();
  const { locale, setLocale, t } = useI18n();
  const tenant = session?.tenants.find((t) => t.id === session.tenantId);
  return (
    <header className="flex items-center gap-4 border-b border-border bg-panel px-4 py-2.5">
      <div className="flex items-center gap-2">
        <span className="flex h-7 w-7 items-center justify-center rounded-md bg-accent text-sm font-bold text-white">
          M
        </span>
        <b className="text-[15px]">MAP</b>
        <small className="text-dim">{t("console_title")}</small>
        {isPlatformAdmin && (
          <span className="rounded-full border border-purple px-2 py-0.5 text-[11px] text-purple">
            平台管理员
          </span>
        )}
      </div>
      <nav className="flex gap-1">
        {NAV.map((n) => (
          <NavLink
            key={n.to}
            to={n.to}
            end={n.end}
            className={({ isActive }) =>
              `rounded-md px-3 py-1.5 text-sm ${
                isActive ? "bg-surface text-accent" : "text-dim hover:bg-surface hover:text-text"
              }`
            }
          >
            {t(n.key)}
          </NavLink>
        ))}
      </nav>
      <div className="flex-1" />
      <button
        onClick={() => setLocale(locale === "zh-CN" ? "en-US" : "zh-CN")}
        className="rounded-md border border-border px-2 py-1 text-xs text-dim hover:text-text"
      >
        {t("language")}
      </button>
      <div className="flex items-center gap-2 text-sm">
        {tenant && <span className="text-text">{tenant.name}</span>}
        <span className="h-6 w-6 rounded-full bg-gradient-to-br from-accent to-purple" />
        <span className="text-dim">{session?.userEmail}</span>
        <button
          onClick={logout}
          title="退出登录"
          className="rounded-md border border-border px-2 py-1 text-dim hover:text-text"
        >
          {t("logout")}
        </button>
      </div>
    </header>
  );
}

export function Layout() {
  return (
    <div className="flex h-full flex-col">
      <Header />
      <main className="min-h-0 flex-1 overflow-hidden">
        <Outlet />
      </main>
    </div>
  );
}
