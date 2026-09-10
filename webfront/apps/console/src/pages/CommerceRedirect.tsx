import { useEffect } from "react";
import { useLocation } from "react-router-dom";

/** Keep old bookmarks usable across both subdomain and same-origin deployments. */
export function CommerceRedirect() {
  const { pathname, search, hash } = useLocation();
  const base = new URL(import.meta.env.VITE_ERP_URL || "/erp/", window.location.origin);
  if (!import.meta.env.VITE_ERP_URL && base.hostname.startsWith("admin.")) {
    base.hostname = base.hostname.replace(/^admin\./, "erp.");
  }
  const target = `${base.href.replace(/\/$/, "")}${pathname}${search}${hash}`;
  useEffect(() => { window.location.replace(target); }, [target]);
  return <p className="p-6">商城运营已迁至 ERP，正在跳转。<a className="text-accent" href={target}>进入 ERP</a></p>;
}
