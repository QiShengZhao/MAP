import { useEffect } from "react";
import { Navigate, Outlet, Route, Routes, useLocation } from "react-router-dom";
import { useAuth } from "@map/shared";
import { trackPageView } from "./lib/analytics";
import { Layout } from "./components/Layout";
import { LoginPage } from "./pages/LoginPage";
import { DashboardPage } from "./pages/DashboardPage";
import { SourcingPage } from "./pages/SourcingPage";
import { StockPage } from "./pages/StockPage";
import { LogisticsPage } from "./pages/LogisticsPage";
import { CustomerPage } from "./pages/CustomerPage";
import { StatsPage } from "./pages/StatsPage";
import { AgentPage } from "./pages/AgentPage";
import { WorkflowEditorPage } from "./pages/agent/WorkflowEditorPage";
import { WorkflowRunsPage } from "./pages/agent/WorkflowRunsPage";
import { StorePage } from "./pages/StorePage";
import { ApacSetupPage } from "./pages/ApacSetupPage";
import { MerchantApiPage } from "./pages/MerchantApiPage";
import { OrderOperationsPage } from "./pages/OrderOperationsPage";
import { WarehouseRoutingPage } from "./pages/WarehouseRoutingPage";
import { InventoryIntegrityPage } from "./pages/InventoryIntegrityPage";
import { DataTransferPage } from "./pages/DataTransferPage";
import { NotificationsPage } from "./pages/NotificationsPage";
import { MemberPage } from "./pages/MemberPage";
import { B2bPage } from "./pages/B2bPage";
import { ApacPaymentsPage } from "./pages/ApacPaymentsPage";
import { DataCatalogPage } from "./pages/DataCatalogPage";
import { ReportsPage } from "./pages/ReportsPage";
import { MarketingPage } from "./pages/MarketingPage";
import { canAccessErpPermission } from "./navigation";

function usePageTracking() {
  const { api } = useAuth();
  const location = useLocation();
  useEffect(() => {
    trackPageView(api);
  }, [api, location.pathname]);
}

function RoleRoute({ permission }: { permission: string }) {
  const { session } = useAuth();
  return session && canAccessErpPermission(permission, session.role)
    ? <Outlet />
    : <Navigate to="/" replace />;
}

export function App() {
  const { session } = useAuth();
  usePageTracking();

  if (!session) {
    return (
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route path="*" element={<Navigate to="/login" replace />} />
      </Routes>
    );
  }

  return (
    <Routes>
      <Route path="/login" element={<Navigate to="/" replace />} />
      <Route element={<Layout />}>
        <Route path="/" element={<DashboardPage />} />
        <Route path="/stats" element={<StatsPage />} />
        <Route path="/reports" element={<ReportsPage />} />
        <Route path="/marketing" element={<MarketingPage />} />
        <Route path="/data-catalog" element={<DataCatalogPage />} />
        <Route element={<RoleRoute permission="erp.sourcing" />}>
        <Route path="/sourcing" element={<SourcingPage />} />
        <Route path="/suppliers" element={<Navigate to="/sourcing?tab=suppliers" replace />} />
        <Route path="/purchase" element={<Navigate to="/sourcing?tab=purchase" replace />} />
        <Route path="/collection" element={<Navigate to="/sourcing?tab=collection" replace />} />
        <Route path="/migration" element={<Navigate to="/sourcing?tab=migration" replace />} />
        <Route path="/listing" element={<Navigate to="/sourcing?tab=listing" replace />} />
        <Route path="/stock" element={<StockPage />} />
        <Route path="/products" element={<Navigate to="/stock?tab=products" replace />} />
        <Route path="/inventory" element={<Navigate to="/stock?tab=inventory" replace />} />
        <Route path="/logistics" element={<LogisticsPage />} />
        <Route path="/carriers" element={<Navigate to="/logistics?tab=carriers" replace />} />
        <Route path="/fulfillment" element={<Navigate to="/logistics?tab=fulfillment" replace />} />
        <Route path="/fulfillment-rules" element={<Navigate to="/logistics?tab=rules" replace />} />
        <Route path="/customers" element={<CustomerPage />} />
        <Route path="/crm" element={<Navigate to="/customers?tab=crm" replace />} />
        <Route path="/support" element={<Navigate to="/customers?tab=support" replace />} />
        <Route path="/agent" element={<AgentPage />} />
        <Route path="/agent/workflows" element={<Navigate to="/agent?tab=workflows" replace />} />
        <Route path="/agent/workflows/:workflowId/edit" element={<WorkflowEditorPage />} />
        <Route path="/agent/workflow-runs" element={<Navigate to="/agent?tab=runs" replace />} />
        <Route path="/agent/workflow-runs/:runId" element={<WorkflowRunsPage />} />
        <Route path="/store" element={<StorePage />} />
        <Route path="/apac-setup" element={<ApacSetupPage />} />
        <Route path="/apac-payments" element={<ApacPaymentsPage />} />
        <Route path="/integrations" element={<MerchantApiPage />} />
        <Route path="/order-operations" element={<OrderOperationsPage />} />
        <Route path="/warehouse-routing" element={<WarehouseRoutingPage />} />
        <Route path="/inventory-integrity" element={<InventoryIntegrityPage />} />
        <Route path="/data-transfer" element={<DataTransferPage />} />
        <Route path="/notifications" element={<NotificationsPage />} />
        <Route path="/members" element={<MemberPage />} />
        <Route path="/b2b" element={<B2bPage />} />
        <Route path="/shop-orders" element={<Navigate to="/store?tab=orders" replace />} />
        <Route path="/after-sale" element={<Navigate to="/store?tab=after-sale" replace />} />
        <Route path="/coupons" element={<Navigate to="/store?tab=coupons" replace />} />
        <Route path="/website" element={<Navigate to="/store?tab=website" replace />} />
        <Route path="/settlement" element={<Navigate to="/store?tab=settlement" replace />} />
        <Route path="/channels" element={<Navigate to="/store?tab=channels" replace />} />
        </Route>
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}
