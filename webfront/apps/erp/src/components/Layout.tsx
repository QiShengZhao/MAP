import { NavLink, Outlet } from "react-router-dom";
import { useAuth } from "@map/shared";

const NAV = [
  { to: "/", key: "总览", end: true, icon: "📊" },
  { to: "/products", key: "产品管理", icon: "📦" },
  { to: "/inventory", key: "库存管理", icon: "🏬" },
  { to: "/suppliers", key: "供应商", icon: "🏭" },
  { to: "/purchase", key: "智能采购", icon: "🛒" },
  { to: "/collection", key: "数据采集", icon: "🧲" },
  { to: "/migration", key: "数据搬家", icon: "🚚" },
  { to: "/listing", key: "刊登上货", icon: "📰" },
  { to: "/carriers", key: "物流承运商", icon: "🚛" },
  { to: "/fulfillment", key: "打单发货", icon: "🧾" },
  { to: "/shop-orders", key: "商城订单", icon: "🛍️" },
  { to: "/after-sale", key: "售后审批", icon: "🛟" },
  { to: "/support", key: "客服工单", icon: "💬" },
  { to: "/coupons", key: "优惠券", icon: "🎫" },
  { to: "/stats", key: "数据统计", icon: "📈" },
  { to: "/agent", key: "Agent 工作台", icon: "🤖" },
];

export function Layout() {
  const { session, logout } = useAuth();
  return (
    <div className="flex h-full">
      <aside className="flex w-48 flex-col border-r border-border bg-panel">
        <div className="flex items-center gap-2 px-4 py-3">
          <span className="flex h-7 w-7 items-center justify-center rounded-md bg-accent text-sm font-bold text-white">
            E
          </span>
          <div>
            <b className="text-[15px]">MAP · ERP</b>
            <small className="block text-dim">一站式跨境运营</small>
          </div>
        </div>
        <nav className="flex flex-1 flex-col gap-0.5 overflow-y-auto px-2 py-2">
          {NAV.map((n) => (
            <NavLink
              key={n.to}
              to={n.to}
              end={n.end}
              className={({ isActive }) =>
                `flex items-center gap-2 rounded-md px-3 py-2 text-sm ${
                  isActive ? "bg-surface text-accent" : "text-dim hover:bg-surface hover:text-text"
                }`
              }
            >
              <span>{n.icon}</span>
              {n.key}
            </NavLink>
          ))}
        </nav>
        <div className="border-t border-border px-4 py-2 text-xs text-dim">
          {session?.userEmail}
        </div>
      </aside>
      <main className="min-w-0 flex-1 overflow-auto p-6">
        <Outlet />
      </main>
      <button
        onClick={logout}
        className="fixed bottom-4 right-4 z-10 rounded-md border border-border bg-panel px-3 py-1.5 text-xs text-dim hover:text-text"
      >
        退出登录
      </button>
    </div>
  );
}
