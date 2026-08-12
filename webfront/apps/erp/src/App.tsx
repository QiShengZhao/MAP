import { useEffect } from "react";
import { Navigate, Route, Routes, useLocation } from "react-router-dom";
import { useAuth } from "@map/shared";
import { trackPageView } from "./lib/analytics";
import { Layout } from "./components/Layout";
import { LoginPage } from "./pages/LoginPage";
import { DashboardPage } from "./pages/DashboardPage";
import { ProductsPage } from "./pages/ProductsPage";
import { InventoryPage } from "./pages/InventoryPage";
import { SuppliersPage } from "./pages/SuppliersPage";
import { PurchasePage } from "./pages/PurchasePage";
import { CollectionPage } from "./pages/CollectionPage";
import { MigrationPage } from "./pages/MigrationPage";
import { ListingPage } from "./pages/ListingPage";
import { FulfillmentPage } from "./pages/FulfillmentPage";
import { CarriersPage } from "./pages/CarriersPage";
import { StatsPage } from "./pages/StatsPage";
import { AgentPage } from "./pages/AgentPage";
import { WorkflowsPage } from "./pages/agent/WorkflowListPage";
import { WorkflowEditorPage } from "./pages/agent/WorkflowEditorPage";
import { WorkflowRunsPage } from "./pages/agent/WorkflowRunsPage";
import { ShopOrdersPage } from "./pages/ShopOrdersPage";
import { AfterSalePage } from "./pages/AfterSalePage";
import { SupportPage } from "./pages/SupportPage";
import { CouponsPage } from "./pages/CouponsPage";
import { WebsitePage } from "./pages/WebsitePage";
import { SettlementPage } from "./pages/SettlementPage";
import { CRMPage } from "./pages/CRMPage";
import { ChannelsPage } from "./pages/ChannelsPage";

function usePageTracking() {
  const { api } = useAuth();
  const location = useLocation();
  useEffect(() => {
    trackPageView(api);
  }, [api, location.pathname]);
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
        <Route path="/products" element={<ProductsPage />} />
        <Route path="/inventory" element={<InventoryPage />} />
        <Route path="/suppliers" element={<SuppliersPage />} />
        <Route path="/purchase" element={<PurchasePage />} />
        <Route path="/collection" element={<CollectionPage />} />
        <Route path="/migration" element={<MigrationPage />} />
        <Route path="/listing" element={<ListingPage />} />
        <Route path="/carriers" element={<CarriersPage />} />
        <Route path="/fulfillment" element={<FulfillmentPage />} />
        <Route path="/stats" element={<StatsPage />} />
        <Route path="/agent" element={<AgentPage />} />
        <Route path="/agent/workflows" element={<WorkflowsPage />} />
        <Route path="/agent/workflows/:workflowId/edit" element={<WorkflowEditorPage />} />
        <Route path="/agent/workflow-runs" element={<WorkflowRunsPage />} />
        <Route path="/agent/workflow-runs/:runId" element={<WorkflowRunsPage />} />
        <Route path="/shop-orders" element={<ShopOrdersPage />} />
        <Route path="/after-sale" element={<AfterSalePage />} />
        <Route path="/support" element={<SupportPage />} />
        <Route path="/coupons" element={<CouponsPage />} />
        <Route path="/website" element={<WebsitePage />} />
        <Route path="/settlement" element={<SettlementPage />} />
      <Route path="/crm" element={<CRMPage />} />
      <Route path="/channels" element={<ChannelsPage />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}
