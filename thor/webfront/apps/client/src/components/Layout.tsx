import { useState } from "react";
import { NavLink, Outlet } from "react-router-dom";
import { useQueryClient } from "@tanstack/react-query";
import { useAuth } from "@thor/shared";
import { useI18n, LANGS } from "../i18n";
import { WorkspaceProvider, useWorkspace } from "./WorkspaceContext";
import { BudgetBanner } from "./BudgetBanner";

const NAV = [
  { to: "/", key: "nav.chat", end: true },
  { to: "/usage", key: "nav.usage" },
  { to: "/memory", key: "nav.memory" },
  { to: "/skills", key: "nav.skills" },
];

function WorkspacePicker() {
  const { user } = useAuth();
  const { t } = useI18n();
  const qc = useQueryClient();
  const { workspaces, workspaceId, setWorkspaceId } = useWorkspace();

  async function create() {
    const name = window.prompt(t("workspace.promptName"), t("workspace.defaultName"));
    if (!name?.trim()) return;
    const { workspace_id } = await user.createWorkspace(name.trim());
    await qc.invalidateQueries({ queryKey: ["workspaces"] });
    setWorkspaceId(workspace_id);
  }

  return (
    <div className="flex min-w-0 items-center gap-2 text-xs text-ink-dim">
      <span className="hidden sm:inline">{t("workspace.title")}</span>
      {workspaces.length > 0 && (
        <select
          value={workspaceId ?? ""}
          onChange={(e) => setWorkspaceId(e.target.value)}
          className="max-w-[140px] rounded-md border border-line bg-white px-2 py-1 text-sm text-ink outline-none focus:border-cobalt-500"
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
        title={t("workspace.new")}
        className="flex h-8 w-8 items-center justify-center rounded-md border border-line bg-white text-ink-dim hover:bg-porcelain-100 hover:text-ink"
      >
        +
      </button>
    </div>
  );
}

function LangPicker() {
  const { lang, setLang } = useI18n();
  return (
    <select
      value={lang}
      onChange={(e) => setLang(e.target.value as (typeof LANGS)[number]["code"])}
      aria-label="Language"
      className="max-w-[130px] rounded-md border border-line bg-white px-1.5 py-1 text-xs text-ink outline-none focus:border-cobalt-500"
    >
      {LANGS.map((l) => (
        <option key={l.code} value={l.code}>
          {l.name}
        </option>
      ))}
    </select>
  );
}

function Header({ onMenu }: { onMenu: () => void }) {
  const { session, logout } = useAuth();
  const { t } = useI18n();
  return (
    <header className="flex items-center gap-3 border-b border-line bg-white px-3 py-2.5 sm:px-4">
      <button
        onClick={onMenu}
        aria-label="Menu"
        className="flex h-9 w-9 items-center justify-center rounded-md border border-line text-ink-dim hover:bg-porcelain-100 lg:hidden"
      >
        ☰
      </button>
      <div className="flex min-w-0 items-center gap-2">
        <span className="flex h-7 w-7 shrink-0 items-center justify-center rounded-md bg-cobalt-600 text-sm font-bold text-white">
          M
        </span>
        <b className="font-serif text-[15px]">MAP</b>
        <small className="hidden text-ink-faint md:inline">{t("client.title")}</small>
      </div>
      <nav className="hidden gap-1 lg:flex">
        {NAV.map((n) => (
          <NavLink
            key={n.to}
            to={n.to}
            end={n.end}
            className={({ isActive }) =>
              `rounded-md px-3 py-1.5 text-sm ${
                isActive ? "bg-cobalt-50 text-cobalt-700" : "text-ink-dim hover:bg-porcelain-100 hover:text-ink"
              }`
            }
          >
            {t(n.key)}
          </NavLink>
        ))}
      </nav>
      <div className="flex-1" />
      <WorkspacePicker />
      <LangPicker />
      <div className="hidden items-center gap-2 text-sm sm:flex">
        <span className="h-6 w-6 rounded-full bg-gradient-to-br from-cobalt-500 to-cobalt-800" />
        <span className="hidden max-w-[140px] truncate text-ink-dim xl:inline">{session?.userEmail}</span>
        <button
          onClick={logout}
          title={t("common.logout")}
          className="flex h-8 w-8 items-center justify-center rounded-md border border-line text-ink-dim hover:bg-porcelain-100 hover:text-ink"
        >
          ↗
        </button>
      </div>
    </header>
  );
}

export function Layout() {
  const [menuOpen, setMenuOpen] = useState(false);
  return (
    <WorkspaceProvider>
      <div className="flex h-full flex-col">
        <Header onMenu={() => setMenuOpen(true)} />
        <BudgetBanner />
        <main className="min-h-0 flex-1 overflow-hidden">
          <Outlet context={{ menuOpen, setMenuOpen }} />
        </main>
      </div>
    </WorkspaceProvider>
  );
}
