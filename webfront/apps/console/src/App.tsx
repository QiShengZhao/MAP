import { Navigate, Route, Routes } from "react-router-dom";
import { Button, useAuth } from "@map/shared";
import { Layout } from "./components/Layout";
import { LoginPage } from "./pages/LoginPage";
import { DashboardPage } from "./pages/DashboardPage";
import { RunsPage } from "./pages/RunsPage";
import { MembersPage } from "./pages/MembersPage";
import { RiskPage } from "./pages/RiskPage";
import { BillingPage } from "./pages/BillingPage";
import { SandboxesPage } from "./pages/SandboxesPage";
import { ConfigPage } from "./pages/ConfigPage";
import { WorkflowsPage } from "./pages/WorkflowsPage";
import { WorkflowEditorPage } from "./pages/WorkflowEditorPage";
import { WorkflowRunsPage } from "./pages/WorkflowRunsPage";
import { McpPage } from "./pages/McpPage";
import { ShopsPage } from "./pages/ShopsPage";
import { PayoutsPage } from "./pages/PayoutsPage";
import { CommerceProductsPage } from "./pages/CommerceProductsPage";
import { CommerceCategoriesPage } from "./pages/CommerceCategoriesPage";
import { CommerceOrdersPage } from "./pages/CommerceOrdersPage";
import { CommerceCouponsPage } from "./pages/CommerceCouponsPage";
import { CommerceBlogPage } from "./pages/CommerceBlogPage";
import { CommerceContentPage } from "./pages/CommerceContentPage";

function NoAdminNotice() {
  const { logout } = useAuth();
  return (
    <div className="flex min-h-full flex-col items-center justify-center gap-4 p-8 text-center">
      <div className="flex h-12 w-12 items-center justify-center rounded-xl bg-err/20 text-2xl">
        ⛔
      </div>
      <h1 className="text-2xl font-semibold">无平台管理员权限</h1>
      <p className="max-w-md text-sm text-dim">
        当前账号不是平台管理员（JWT 缺少 padm 声明），无法进入平台管理后台。
        请联系平台所有者将账号设为平台管理员。
      </p>
      <Button variant="ghost" onClick={logout} className="mt-2">
        退出登录
      </Button>
    </div>
  );
}

export function App() {
  const { session, isPlatformAdmin } = useAuth();

  if (!session) {
    return (
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route path="*" element={<Navigate to="/login" replace />} />
      </Routes>
    );
  }

  if (!isPlatformAdmin) {
    return <NoAdminNotice />;
  }

  return (
    <Routes>
      <Route path="/login" element={<Navigate to="/" replace />} />
      <Route element={<Layout />}>
        <Route path="/" element={<DashboardPage />} />
        <Route path="/runs" element={<RunsPage />} />
        <Route path="/members" element={<MembersPage />} />
        <Route path="/risk" element={<RiskPage />} />
        <Route path="/billing" element={<BillingPage />} />
        <Route path="/sandboxes" element={<SandboxesPage />} />
        <Route path="/config" element={<ConfigPage />} />
        <Route path="/workflows" element={<WorkflowsPage />} />
        <Route path="/workflows/:workflowId/edit" element={<WorkflowEditorPage />} />
        <Route path="/workflow-runs" element={<WorkflowRunsPage />} />
        <Route path="/workflow-runs/:runId" element={<WorkflowRunsPage />} />
        <Route path="/mcp" element={<McpPage />} />
        <Route path="/shops" element={<ShopsPage />} />
        <Route path="/payouts" element={<PayoutsPage />} />
        <Route path="/commerce/products" element={<CommerceProductsPage />} />
        <Route path="/commerce/categories" element={<CommerceCategoriesPage />} />
        <Route path="/commerce/orders" element={<CommerceOrdersPage />} />
        <Route path="/commerce/coupons" element={<CommerceCouponsPage />} />
        <Route path="/commerce/blog" element={<CommerceBlogPage />} />
        <Route path="/commerce/content" element={<CommerceContentPage />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}
