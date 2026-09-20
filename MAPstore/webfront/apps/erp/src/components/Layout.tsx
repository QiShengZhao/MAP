import { useEffect, useMemo, useRef, useState } from "react";
import { Link, NavLink, Outlet, useLocation } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { useCommerceAuth } from "../commerceAuth";
import { canAccessErpRoute, ERP_NAVIGATION, ERP_WORKSPACE_TABS, erpSearchEntries } from "../navigation";
import { CommandPalette } from "./CommandPalette";
import { SettingsMenu } from "./SettingsMenu";

const GROUPS = [
  { label: "日常经营", routes: ["/", "/exceptions"] },
  { label: "业务工作区", routes: ["/stock", "/sourcing", "/orders", "/logistics", "/customers", "/marketing", "/store"] },
  { label: "管理与分析", routes: ["/screen", "/stats", "/tools"] },
];

function StoreSwitcher({ session }: { session: ReturnType<typeof useCommerceAuth>["session"] }) {
  const { switchTenant } = useCommerceAuth();
  const queryClient = useQueryClient();
  const [open, setOpen] = useState(false);
  const [state, setState] = useState<"idle" | "loading" | "error">("idle");
  const rootRef = useRef<HTMLDivElement>(null);
  useEffect(() => {
    if (!open) return;
    const close = (event: MouseEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", close);
    return () => document.removeEventListener("mousedown", close);
  }, [open]);
  if (!session || session.isPlatformAdmin || session.accountType !== "self_operated") return null;
  const stores = session.tenants.filter(item => item.commerce_kind === "self_operated");
  const activeTenantId = session.tenantId;
  const current = stores.find(item => item.id === activeTenantId);
  async function selectStore(id: string) {
    if (id === activeTenantId) { setOpen(false); return; }
    const dirty = Boolean(document.querySelector("[data-unsaved='true'], form[data-dirty='true']"));
    if (dirty && !window.confirm("当前页面有未保存内容，切换商城会清理页面缓存。确定继续吗？")) return;
    setState("loading");
    try {
      await queryClient.cancelQueries();
      await switchTenant(id);
      // Tenant is part of every query key only by convention in older pages;
      // clear all caches here so a stale list can never cross store boundary.
      queryClient.clear();
      window.location.assign(`${import.meta.env.BASE_URL}`);
    } catch {
      setState("error");
    }
  }
  return <div ref={rootRef} className="relative mx-3 mb-2 mt-4">
    <button type="button" aria-haspopup="listbox" aria-expanded={open}
      onKeyDown={event => {
        if (event.key === "Escape") { event.preventDefault(); setOpen(false); }
        if (event.key === "ArrowDown" && stores.length > 1) { event.preventDefault(); setOpen(true); }
      }}
      onClick={() => { if (stores.length > 1) setOpen(value => !value); setState("idle"); }}
      className="w-full rounded-lg border border-accent/30 bg-accent/5 px-3 py-3 text-left hover:border-accent focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent">
      <span className="block text-[11px] text-accent">平台自营商城 · {stores.length} 家</span>
      <span className="mt-1 block truncate text-sm font-medium" title={current?.name}>{current?.name || session.tenantId}</span>
      <span className="mt-1 block text-[11px] text-dim">{stores.length > 1 ? "打开商城切换器" : "当前商城"}</span>
    </button>
    {open && stores.length > 1 && <div role="listbox" aria-label="自营商城列表" className="absolute inset-x-0 top-full z-30 mt-1 rounded-lg border border-border bg-panel p-1 shadow-lg">
      {stores.map(item => <button type="button" role="option" aria-selected={item.id === session.tenantId}
        key={item.id} disabled={state === "loading"} onClick={() => void selectStore(item.id)}
        onKeyDown={event => {
          const options = Array.from(event.currentTarget.parentElement?.querySelectorAll<HTMLButtonElement>("[role='option']") || []);
          const index = options.indexOf(event.currentTarget);
          if (event.key === "Escape") { event.preventDefault(); setOpen(false); }
          if (event.key === "ArrowDown" || event.key === "ArrowUp") {
            event.preventDefault();
            const next = (index + (event.key === "ArrowDown" ? 1 : -1) + options.length) % options.length;
            options[next]?.focus();
          }
        }}
        className="flex w-full items-center justify-between gap-2 rounded-md px-3 py-2 text-left text-sm hover:bg-surface disabled:cursor-wait disabled:opacity-60">
        <span className="min-w-0 truncate">{item.name || item.id}<span className="ml-2 text-xs text-dim">{item.role}</span></span>
        {item.id === session.tenantId && <span className="shrink-0 text-xs text-accent">当前</span>}
      </button>)}
      {state === "loading" && <p role="status" className="px-3 py-2 text-xs text-dim">正在切换商城…</p>}
      {state === "error" && <p role="alert" className="px-3 py-2 text-xs text-err">切换失败，当前商城未变，请重试。</p>}
    </div>}
  </div>;
}

export function Layout() {
  const { session } = useCommerceAuth();
  const location = useLocation();
  const [commandOpen, setCommandOpen] = useState(false);
  const [collapsed, setCollapsed] = useState(() => localStorage.getItem("erp.sidebar.collapsed") === "1");
  const visible = useMemo(() => ERP_NAVIGATION.filter(item => session && canAccessErpRoute(item.route, session.role, session.isPlatformAdmin)), [session]);
  const commands = useMemo(() => session ? erpSearchEntries(session.role, session.isPlatformAdmin) : [], [session]);
  const page = ERP_NAVIGATION.find(item => item.route === location.pathname);
  const tab = ERP_WORKSPACE_TABS[location.pathname]?.find(item => item.key === new URLSearchParams(location.search).get("tab"));
  const tenant = session?.tenants.find(item => item.id === session.tenantId);
  const t02TouchTargets = location.pathname === "/store/design" || location.pathname === "/marketing" || (location.pathname === "/orders" && new URLSearchParams(location.search).get("tab") === "after-sale");
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") { event.preventDefault(); setCommandOpen(value => !value); }
    };
    window.addEventListener("keydown", onKeyDown); return () => window.removeEventListener("keydown", onKeyDown);
  }, []);
  useEffect(() => { document.title = `${tab?.label ?? page?.label ?? "设置"} · MAP ERP`; }, [page?.label, tab?.label]);
  const toggle = () => { setCollapsed(value => { localStorage.setItem("erp.sidebar.collapsed", value ? "0" : "1"); return !value; }); };
  return <div className={`erp-shell flex h-full min-w-[1024px] bg-bg ${t02TouchTargets ? "erp-t02-touch-targets" : ""}`}>
    <a href="#erp-main" className="sr-only focus:not-sr-only focus:fixed focus:left-4 focus:top-4 focus:z-50 focus:rounded focus:bg-panel focus:p-3">跳到主要内容</a>
    <aside aria-label="ERP 主导航" className={`flex shrink-0 flex-col border-r border-border bg-panel ${collapsed ? "w-[76px]" : "w-[224px]"}`}>
      <Link to="/" aria-label="MAP ERP 工作台" className="flex h-16 items-center gap-3 border-b border-border/60 px-5"><b className="text-lg font-bold tracking-tight text-accent">{collapsed ? "M" : "MAP"}</b>{!collapsed && <span className="border-l border-border pl-3 text-sm font-semibold">电商工作台</span>}</Link>
      {!collapsed && session?.accountType === "self_operated" ? <StoreSwitcher session={session} /> : !collapsed && <Link to="/settings?section=workspace" className="mx-3 mb-2 mt-4 rounded-lg border border-border bg-surface/60 px-3 py-3 hover:border-accent"><span className="block text-[11px] text-dim">{session?.accountType === "platform_manager" ? "平台管理账号" : "普通商户账号"}</span><span className="mt-1 block truncate text-sm font-medium" title={tenant?.name}>{session?.isPlatformAdmin ? "全平台管理" : tenant?.name || session?.tenantId || "未选择工作空间"}</span><span className="mt-1 block text-[11px] text-dim">{session?.isPlatformAdmin ? "账号设置" : "查看所属店铺"}</span></Link>}
      <nav className="min-h-0 flex-1 overflow-y-auto px-3 py-3">{GROUPS.map(group => {
        const items = group.routes.map(route => visible.find(item => item.route === route)).filter(item => item != null);
        if (!items.length) return null;
        return <div key={group.label} className="mb-5">{!collapsed && <p className="mb-2 px-3 text-[11px] font-medium text-dim">{group.label}</p>}<div className="space-y-1">{items.map(item => <NavLink key={item.route} to={item.route} end title={item.description} aria-label={item.label} className={({ isActive }) => `block rounded-lg border px-3 py-2.5 text-[13px] transition-colors ${isActive ? "border-accent/10 bg-accent/10 font-semibold text-accent" : "border-transparent text-dim hover:bg-surface hover:text-text"} ${collapsed ? "text-center" : ""}`}>{collapsed ? item.label.slice(0, 2) : item.label}</NavLink>)}</div></div>;
      })}</nav>
      <div className="border-t border-border px-3 py-3"><button onClick={toggle} aria-label={collapsed ? "展开侧边栏" : "收起侧边栏"} className="w-full rounded-lg px-2 py-2 text-xs text-dim hover:bg-surface">{collapsed ? "展开" : "收起侧边栏"}</button></div>
    </aside>
    <div className="flex min-w-0 flex-1 flex-col">
      <header className={`${location.pathname === "/screen" ? "hidden" : "flex"} h-16 shrink-0 items-center justify-between gap-5 border-b border-border bg-panel px-7`}>
        <nav aria-label="页面位置" className="min-w-0"><ol className="flex items-center gap-2 text-sm"><li><Link className="text-dim hover:text-accent" to="/">工作台</Link></li>{location.pathname !== "/" && <><li aria-hidden className="text-dim/50">/</li><li className={tab ? "text-dim" : "font-medium"}>{page?.label ?? "设置"}</li></>}{tab && <><li aria-hidden className="text-dim/50">/</li><li className="truncate font-medium">{tab.label}</li></>}</ol></nav>
        <div className="flex shrink-0 items-center gap-3"><button onClick={() => setCommandOpen(true)} aria-label="打开全局搜索与命令面板" className="flex w-56 items-center justify-between rounded-lg border border-border bg-surface/60 px-3 py-2 text-xs text-dim"><span>搜索功能，例如：上架、发货</span><kbd className="text-[10px]">⌘ K</kbd></button><SettingsMenu /></div>
      </header>
      <main id="erp-main" tabIndex={-1} className="min-h-0 min-w-0 flex-1 overflow-auto"><div className={location.pathname === "/screen" ? "h-full w-full" : "mx-auto w-full max-w-[1680px] px-7 py-6"}><Outlet /></div></main>
    </div>
    <CommandPalette open={commandOpen} onClose={() => setCommandOpen(false)} items={commands} />
  </div>;
}
