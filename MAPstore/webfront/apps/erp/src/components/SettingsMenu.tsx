import { Settings } from "lucide-react";
import { NavLink } from "react-router-dom";
import { useCommerceAuth } from "../commerceAuth";

export function SettingsMenu() {
  const { session } = useCommerceAuth();
  const email = session?.userEmail;
  return (
    <NavLink to="/settings" aria-label="设置" title={email || "设置"}
      className={({ isActive }) => `flex items-center gap-2.5 rounded-lg p-1.5 pr-2.5 text-[13px] font-medium transition-colors ${isActive ? "bg-accent/10 text-accent" : "hover:bg-surface"}`}>
      {email && <>
        <span className="grid h-8 w-8 place-items-center rounded-full bg-blue-100 text-sm font-semibold text-blue-800">{email.charAt(0).toUpperCase()}</span>
        <span className="max-w-28 truncate xl:max-w-44">{email.split("@")[0]}</span>
      </>}
      <Settings size={17} aria-hidden="true" className="text-dim" />
      {!email && "设置"}
    </NavLink>
  );
}
