import { useId, type ReactNode, type KeyboardEvent } from "react";
import { Link, Navigate, useLocation, useSearchParams } from "react-router-dom";
import { useCommerceAuth } from "../commerceAuth";
import { canAccessWorkspaceTab, ERP_WORKSPACE_TABS } from "../navigation";

export interface WorkspaceTab { key: string; label?: string; platformOnly?: boolean; content: ReactNode }
export function WorkspaceTabs({ tabs }: { tabs: WorkspaceTab[] }) {
  const { session } = useCommerceAuth();
  const [params, setParams] = useSearchParams();
  const { pathname } = useLocation();
  const panelId = useId();
  const catalog = ERP_WORKSPACE_TABS[pathname];
  const all = tabs.map(tab => ({ description: "", ...tab, ...catalog?.find(item => item.key === tab.key) })).sort((a, b) => (catalog?.findIndex(item => item.key === a.key) ?? 0) - (catalog?.findIndex(item => item.key === b.key) ?? 0));
  const visible = all.filter(tab => session && canAccessWorkspaceTab(pathname, { ...tab, label: tab.label ?? tab.key }, session.role, session.isPlatformAdmin));
  const requested = params.get("tab") ?? visible[0]?.key;
  const selected = all.find(tab => tab.key === requested);
  const permitted = visible.some(tab => tab.key === requested);
  const primary = visible.filter(tab => session?.isPlatformAdmin || !tab.secondary);
  const secondary = visible.filter(tab => !session?.isPlatformAdmin && tab.secondary);
  const choose = (key: string) => {
    if (document.querySelector('[data-unsaved="true"], form[data-dirty="true"]') && !window.confirm("当前页面有未保存内容，确认切换并放弃修改？")) return;
    setParams({ tab: key });
  };
  if (selected && !permitted) return <div role="alert" className="rounded-xl border border-border bg-panel p-6"><h2 className="font-semibold">{selected.platformOnly ? "此功能仅限平台管理员" : "当前角色无权访问此功能"}</h2><p className="mt-2 text-sm text-dim">请使用当前工作空间允许的功能，或联系管理员核对权限。</p><Link className="mt-4 inline-block text-sm text-accent underline" to={visible[0] ? `${pathname}?tab=${visible[0].key}` : "/"}>返回可用工作区</Link></div>;
  if (!selected) return <Navigate to={visible[0] ? `${pathname}?tab=${visible[0].key}` : "/"} replace />;
  const moveFocus = (event: KeyboardEvent<HTMLButtonElement>, index: number) => {
    const next = event.key === "ArrowRight" ? (index + 1) % primary.length : event.key === "ArrowLeft" ? (index - 1 + primary.length) % primary.length : event.key === "Home" ? 0 : event.key === "End" ? primary.length - 1 : -1;
    if (next < 0) return;
    event.preventDefault();
    const buttons = event.currentTarget.parentElement?.querySelectorAll<HTMLButtonElement>('[role="tab"]');
    choose(primary[next].key); buttons?.[next]?.focus();
  };
  return <div className="space-y-5">
    <div className="rounded-xl border border-border bg-panel px-5 pt-2">
      <div className="flex items-center justify-between gap-4">
        <div role="tablist" aria-label="工作区功能" className="flex min-w-0 gap-5">{primary.map((tab, index) => <button key={tab.key} id={`${panelId}-${tab.key}`} role="tab" aria-selected={tab.key === requested} aria-controls={panelId} tabIndex={tab.key === requested || selected.secondary && index === 0 ? 0 : -1} onKeyDown={event => moveFocus(event, index)} onClick={() => choose(tab.key)} className={`whitespace-nowrap border-b-2 px-1 py-3 text-sm font-medium ${tab.key === requested ? "border-accent text-accent" : "border-transparent text-dim hover:text-text"}`}>{tab.label}</button>)}</div>
        {secondary.length > 0 && <label className="flex shrink-0 items-center gap-2 text-xs text-dim"><span>更多功能</span><select aria-label="更多工作区功能" value={selected.secondary ? selected.key : ""} onChange={event => { if (event.target.value) choose(event.target.value); }} className="max-w-48 rounded-md border border-border bg-panel px-2 py-1.5 text-sm text-text"><option value="" disabled>配置与管理</option>{secondary.map(tab => <option key={tab.key} value={tab.key}>{tab.label}{tab.platformOnly ? " · 平台" : ""}</option>)}</select></label>}
      </div>
      <div className="flex items-center justify-between gap-4 border-t border-border/60 py-3 text-xs text-dim"><p>{selected.description}</p><span className={`shrink-0 rounded-full px-2 py-1 ${selected.platformOnly ? "bg-amber-50 text-amber-800" : "bg-surface"}`}>{session?.isPlatformAdmin ? "平台管理范围" : session?.accountType === "self_operated" ? "自营店经营范围" : "当前商户店铺"}</span></div>
    </div>
    <section key={requested} id={panelId} role="tabpanel" aria-label={selected.label} tabIndex={0}>{selected.content}</section>
  </div>;
}
