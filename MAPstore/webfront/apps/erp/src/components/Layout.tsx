import { useEffect, useMemo, useRef, useState } from "react";
import { ChevronRight, ChevronsUpDown, PanelLeftClose, PanelLeftOpen, Search, ShieldCheck, Store } from "lucide-react";
import { BrandMark } from "./BrandMark";
import { WorkspaceIcon } from "./WorkspaceIcon";
import { canEditOwnStorefront } from "../storefront/permissions";
import { Link, NavLink, Outlet, useLocation } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { useCommerceAuth } from "../commerceAuth";
import { canAccessWorkspaceTab, canAccessErpRoute, ERP_NAVIGATION, ERP_WORKSPACE_TABS, erpSearchEntries } from "../navigation";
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
  const triggerRef = useRef<HTMLButtonElement>(null);
  useEffect(() => {
    if (!open) return;
    rootRef.current?.querySelector<HTMLButtonElement>('[role="option"][aria-selected="true"]')?.focus();
    const close = (event: MouseEvent | FocusEvent) => {
      if (!rootRef.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("mousedown", close);
    document.addEventListener("focusin", close);
    return () => {
      document.removeEventListener("mousedown", close);
      document.removeEventListener("focusin", close);
    };
  }, [open]);
  if (!session || session.isPlatformAdmin || session.accountType !== "self_operated") return null;
  const stores = session.tenants.filter(item => item.commerce_kind === "self_operated");
  const activeTenantId = session.tenantId;
  const current = stores.find(item => item.id === activeTenantId);
  async function selectStore(id: string) {
    if (id === activeTenantId) { setOpen(false); triggerRef.current?.focus(); return; }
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
  return <div ref={rootRef} className="relative z-20 mx-3 mt-1 text-text">
    <button ref={triggerRef} type="button" aria-haspopup={stores.length > 1 ? "listbox" : undefined} aria-expanded={stores.length > 1 ? open : undefined} disabled={stores.length <= 1}
      onKeyDown={event => {
        if (event.key === "Escape") { event.preventDefault(); setOpen(false); triggerRef.current?.focus(); }
        if (event.key === "ArrowDown" && stores.length > 1) { event.preventDefault(); setOpen(true); }
      }}
      onClick={() => { if (stores.length > 1) setOpen(value => !value); setState("idle"); }}
      className="erp-tenant w-full text-left">
      <Store size={18} className="shrink-0" aria-hidden="true" />
      <span className="min-w-0 flex-1">
        <span className="block text-[11px] text-slate-300">平台自营商城 · {stores.length} 家</span>
        <span className="mt-0.5 block truncate text-[13px] font-medium" title={current?.name}>{current?.name || session.tenantId}</span>
      </span>
      {stores.length > 1 && <ChevronsUpDown size={15} aria-hidden="true" />}
    </button>
    {open && stores.length > 1 && <div role="listbox" aria-label="自营商城列表" className="absolute inset-x-0 top-full z-30 mt-1 max-h-[55vh] overflow-y-auto rounded-lg border border-border bg-panel p-1 shadow-lg">
      {stores.map(item => <button type="button" role="option" aria-selected={item.id === session.tenantId}
        key={item.id} disabled={state === "loading"} onClick={() => void selectStore(item.id)}
        onKeyDown={event => {
          const options = Array.from(event.currentTarget.parentElement?.querySelectorAll<HTMLButtonElement>("[role='option']") || []);
          const index = options.indexOf(event.currentTarget);
          if (event.key === "Escape") { event.preventDefault(); setOpen(false); triggerRef.current?.focus(); }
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
  const commands = useMemo(() => {
    if (!session) return [];
    const entries = erpSearchEntries(session.role, session.isPlatformAdmin);
    const store = entries.find(item => item.route === "/store");
    if (store && canEditOwnStorefront(session)) {
      entries.push({ ...store, route: "/store/design", label: "店铺装修", description: "编辑店铺页面和买家端预览" });
    }
    return entries;
  }, [session]);
  const design = location.pathname === "/store/design";
  const page = visible.find(item => item.route === (design ? "/store" : location.pathname));
  const requested = new URLSearchParams(location.search).get("tab");
  const tab = ERP_WORKSPACE_TABS[location.pathname]?.find(item =>
    (!requested || item.key === requested) && session && canAccessWorkspaceTab(location.pathname, item, session.role, session.isPlatformAdmin));
  const current = design || (location.pathname === "/store" && requested === "design" && canEditOwnStorefront(session))
    ? "店铺装修" : tab?.label;
  const title = page?.label ?? (location.pathname === "/fulfillment-pda" ? "拣货与复核" : "设置");
  const mainRef = useRef<HTMLElement>(null);
  useEffect(() => { mainRef.current?.scrollTo?.(0, 0); }, [location.pathname, requested]);
  const tenant = session?.tenants.find(item => item.id === session.tenantId);
  const t02TouchTargets = location.pathname === "/store/design" || location.pathname === "/marketing" || (location.pathname === "/orders" && new URLSearchParams(location.search).get("tab") === "after-sale");
  useEffect(() => {
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.isComposing || document.querySelector("dialog[open]")) return;
      if ((event.metaKey || event.ctrlKey) && event.key.toLowerCase() === "k") { event.preventDefault(); setCommandOpen(value => !value); }
    };
    window.addEventListener("keydown", onKeyDown); return () => window.removeEventListener("keydown", onKeyDown);
  }, []);
  useEffect(() => { document.title = `${current ?? title} · MAP ERP`; }, [title, current]);
  const toggle = () => { setCollapsed(value => { localStorage.setItem("erp.sidebar.collapsed", value ? "0" : "1"); return !value; }); };
  return <div className={`erp-shell flex h-full min-w-[1024px] bg-bg ${t02TouchTargets ? "erp-t02-touch-targets" : ""}`}>
    <a href="#erp-main" className="sr-only focus:not-sr-only focus:fixed focus:left-4 focus:top-4 focus:z-50 focus:rounded focus:bg-panel focus:p-3">跳到主要内容</a>
    <aside aria-label="ERP 主导航" className={`erp-rail flex shrink-0 flex-col text-white ${collapsed ? "w-[72px]" : "w-[216px]"}`}>
      <Link to="/" aria-label="MAP ERP 工作台" className="flex h-[68px] shrink-0 items-center gap-2.5 whitespace-nowrap px-[18px]">
        <BrandMark className="h-9 w-9 shrink-0" />
        {!collapsed && <><b className="text-xl tracking-tight">{"MAP"}</b><span className="border-l border-white/25 pl-2.5 text-[13px] font-medium text-blue-100">电商工作台</span></>}
      </Link>
      {!collapsed && (session?.accountType === "self_operated" ? <StoreSwitcher session={session} /> :
        <Link to="/settings?section=workspace" className="erp-tenant mx-3 mt-1" title="查看工作空间">
          {session?.isPlatformAdmin ? <ShieldCheck size={18} aria-hidden="true" /> : <Store size={18} aria-hidden="true" />}
          <span className="min-w-0 flex-1">
            <span className="block text-[11px] text-slate-300">{session?.isPlatformAdmin ? "平台管理账号" : "普通商户账号"}</span>
            <span className="mt-0.5 block truncate text-[13px] font-medium" title={tenant?.name}>
              {session?.isPlatformAdmin ? "全平台管理" : tenant?.name || session?.tenantId || "未选择工作空间"}
            </span>
          </span>
          <ChevronRight size={15} aria-hidden="true" />
        </Link>)}
      <nav className="min-h-0 flex-1 overflow-y-auto px-3 py-3">
        {GROUPS.map(group => {
          const items = group.routes.map(route => visible.find(item => item.route === route)).filter(item => item != null);
          if (!items.length) return null;
          return <div className="erp-nav-group" key={group.label}>
            {!collapsed && <p className="mb-1.5 px-3 text-[11px] font-medium tracking-wider text-slate-400">{group.label}</p>}
            {items.map(item => (
              <NavLink key={item.route} to={item.route} end={item.route !== "/store"}
                title={collapsed ? item.label : item.description} aria-label={item.label}
                className={`erp-nav-item ${collapsed ? "justify-center" : "px-3"}`}>
                <WorkspaceIcon route={item.route} />
                {!collapsed && item.label}
              </NavLink>
            ))}
          </div>;
        })}
      </nav>
      <div className="border-t border-white/10 px-3 py-2">
        <button onClick={toggle} aria-label={collapsed ? "展开侧边栏" : "收起侧边栏"} title={collapsed ? "展开侧边栏" : undefined}
          className={`erp-nav-item w-full ${collapsed ? "justify-center" : "px-3"}`}>
          {collapsed ? <PanelLeftOpen size={18} /> : <><PanelLeftClose size={18} />收起侧边栏</>}
        </button>
      </div>
    </aside>
    <div className="flex min-w-0 flex-1 flex-col">
      {location.pathname !== "/screen" && <header className="flex h-[60px] shrink-0 items-center justify-between gap-3 border-b border-border bg-panel px-6">
        <nav aria-label="页面位置" className="min-w-0">
          <ol className="flex items-center gap-2 whitespace-nowrap text-[13px]">
            <li><Link className="flex items-center gap-2 text-dim hover:text-accent" to="/"><WorkspaceIcon route="/" />工作台</Link></li>
            {location.pathname !== "/" && <>
              <li aria-hidden><ChevronRight size={14} className="text-slate-400" /></li>
              <li className={current ? "text-dim" : "font-semibold"}>{title}</li>
            </>}
            {current && <>
              <li aria-hidden><ChevronRight size={14} className="text-slate-400" /></li>
              <li aria-current="page" className="truncate font-semibold">{current}</li>
            </>}
          </ol>
        </nav>
        <div className="flex shrink-0 items-center gap-4">
          <button type="button" onClick={() => setCommandOpen(true)} aria-label="打开全局搜索与命令面板" aria-haspopup="dialog" aria-keyshortcuts="Meta+k Control+k"
            className="flex h-9 w-56 items-center gap-2 rounded-lg border border-border bg-surface/80 px-2.5 text-[13px] text-dim transition-colors hover:border-accent/50 hover:bg-panel xl:w-72">
            <Search size={16} aria-hidden="true" />搜索业务功能
            <kbd className="ml-auto rounded border border-border bg-panel px-1.5 py-0.5 font-sans text-[11px]">{/Mac/.test(navigator.platform) ? "⌘" : "Ctrl"} K</kbd>
          </button>
          <span className="h-5 border-l border-border" aria-hidden="true" />
          <SettingsMenu />
        </div>
      </header>}
      <main ref={mainRef} id="erp-main" tabIndex={-1} className="min-h-0 min-w-0 flex-1 overflow-auto">
        <div className={location.pathname === "/screen" ? "h-full w-full" : "mx-auto w-full max-w-[1680px] p-5 xl:p-6"}><Outlet /></div>
      </main>
    </div>
    <CommandPalette open={commandOpen} onClose={() => setCommandOpen(false)} items={commands} />
  </div>;
}
