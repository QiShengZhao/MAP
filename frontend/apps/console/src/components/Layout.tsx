import { NavLink, Outlet } from "react-router-dom";
import { useAuth } from "@map/shared";

const NAV = [
  { to: "/", label: "概览", end: true },
  { to: "/runs", label: "运行" },
  { to: "/members", label: "成员" },
  { to: "/risk", label: "风控" },
  { to: "/billing", label: "计费" },
  { to: "/sandboxes", label: "沙箱" },
  { to: "/config", label: "配置" },
];

function Header() {
  const { session, isPlatformAdmin, logout } = useAuth();
  const tenant = session?.tenants.find((t) => t.id === session.tenantId);
  return (
    <header className="flex items-center gap-4 border-b border-border bg-panel px-4 py-2.5">
      <div className="flex items-center gap-2">
        <span className="flex h-7 w-7 items-center justify-center rounded-md bg-accent text-sm font-bold text-white">
          M
        </span>
        <b className="text-[15px]">MAP</b>
        <small className="text-dim">管理后台</small>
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
            {n.label}
          </NavLink>
        ))}
      </nav>
      <div className="flex-1" />
      <div className="flex items-center gap-2 text-sm">
        {tenant && <span className="text-text">{tenant.name}</span>}
        <span className="h-6 w-6 rounded-full bg-gradient-to-br from-accent to-purple" />
        <span className="text-dim">{session?.userEmail}</span>
        <button
          onClick={logout}
          title="退出登录"
          className="rounded-md border border-border px-2 py-1 text-dim hover:text-text"
        >
          退出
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
