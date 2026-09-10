import { NavLink } from "react-router-dom";

export function SettingsMenu() {
  return <NavLink to="/settings" className={({ isActive }) => `flex h-8 shrink-0 items-center rounded-md border px-3 text-xs font-medium transition-colors focus-visible:outline focus-visible:outline-2 focus-visible:outline-accent ${isActive ? "border-accent/20 bg-accent/10 text-accent" : "border-border bg-panel text-dim hover:bg-surface hover:text-text"}`}>设置</NavLink>;
}
