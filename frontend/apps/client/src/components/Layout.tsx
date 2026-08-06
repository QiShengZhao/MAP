import { NavLink, Outlet } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { useAuth, useI18n } from "@map/shared";
import { WorkspaceProvider, useWorkspace } from "./WorkspaceContext";
import { BudgetBanner } from "./BudgetBanner";

const NAV = [
  { to: "/", key: "nav_chat", end: true },
  { to: "/usage", key: "nav_usage" },
  { to: "/memory", key: "nav_memory" },
  { to: "/skills", key: "nav_skills" },
];

function WorkspacePicker() {
  const { user } = useAuth();
  const { t } = useI18n();
  const qc = useQueryClient();
  const { workspaces, workspaceId, setWorkspaceId } = useWorkspace();

  async function create() {
    const name = window.prompt("新建工作区名称", "默认工作区");
    if (!name?.trim()) return;
    const { workspace_id } = await user.createWorkspace(name.trim());
    await qc.invalidateQueries({ queryKey: ["workspaces"] });
    setWorkspaceId(workspace_id);
  }

  return (
    <label className="flex items-center gap-2 text-xs text-dim">
      {t("workspace")}
      {workspaces.length > 0 && (
        <select
          value={workspaceId ?? ""}
          onChange={(e) => setWorkspaceId(e.target.value)}
          className="rounded-md border border-border bg-panel px-2 py-1 text-sm text-text outline-none focus:border-accent"
        >
          {workspaces.map((w) => (
            <option key={w.id} value={w.id}>
              {w.name}
            </option>
          ))}
        </select>
      )}
      <button
        onClick={create}
        title={t("new_workspace")}
        className="rounded-md border border-border px-2 py-1 text-dim hover:bg-surface hover:text-text"
      >
        + {t("new_workspace")}
      </button>
    </label>
  );
}

function Header() {
  const { session, logout } = useAuth();
  const { locale, setLocale, t } = useI18n();
  return (
    <header className="flex items-center gap-4 border-b border-border bg-panel px-4 py-2.5">
      <div className="flex items-center gap-2">
        <span className="flex h-7 w-7 items-center justify-center rounded-md bg-accent text-sm font-bold text-white">
          M
        </span>
        <b className="text-[15px]">MAP</b>
        <small className="text-dim">{t("client_title")}</small>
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
      <WorkspacePicker />
      <button
        onClick={() => setLocale(locale === "zh-CN" ? "en-US" : "zh-CN")}
        className="rounded-md border border-border px-2 py-1 text-xs text-dim hover:text-text"
      >
        {t("language")}
      </button>
      <div className="flex items-center gap-2 text-sm">
        <span className="h-6 w-6 rounded-full bg-gradient-to-br from-accent to-purple" />
        <span className="text-dim">{session?.userEmail}</span>
        <button
          onClick={logout}
          title={t("logout")}
          className="rounded-md border border-border px-2 py-1 text-dim hover:text-text"
        >
          ↗
        </button>
      </div>
    </header>
  );
}

export function Layout() {
  return (
    <WorkspaceProvider>
      <div className="flex h-full flex-col">
        <Header />
        <BudgetBanner />
        <main className="min-h-0 flex-1 overflow-hidden">
          <Outlet />
        </main>
      </div>
    </WorkspaceProvider>
  );
}
