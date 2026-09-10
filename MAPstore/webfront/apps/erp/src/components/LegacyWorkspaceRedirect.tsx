import { Navigate, useLocation } from "react-router-dom";
import { ERP_LEGACY_ROUTE_COMPAT } from "../navigation";
export function LegacyWorkspaceRedirect() {
  const location = useLocation();
  const destination = ERP_LEGACY_ROUTE_COMPAT[location.pathname] ?? "/";
  const [path, query] = destination.split("?");
  const params = new URLSearchParams(location.search);
  params.delete("tab");
  new URLSearchParams(query).forEach((value, key) => params.set(key, value));
  return <Navigate to={`${path}${params.size ? `?${params}` : ""}${location.hash}`} replace />;
}
