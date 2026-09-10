import { Navigate, useSearchParams } from "react-router-dom";
import { WorkspaceTabs } from "../components/WorkspaceTabs";
import { SuppliersPage } from "./SuppliersPage";
import { PurchasePage } from "./PurchasePage";
import { B2bPage } from "./B2bPage";
export function SourcingPage() {
  const [params] = useSearchParams();
  const active = params.get("tab");
  if (active && ["collection", "migration", "listing"].includes(active)) {
    const next = new URLSearchParams(params); return <Navigate to={`/stock?${next}`} replace />;
  }
  return <WorkspaceTabs tabs={[
    { key: "suppliers", content: <SuppliersPage /> },
    { key: "purchase", content: <PurchasePage /> },
    { key: "b2b", content: <B2bPage /> },
  ]} />;
}
