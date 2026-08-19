import { Navigate, Route, Routes } from "react-router-dom";
import { Button, useAuth } from "@map/shared";
import { Layout } from "./components/Layout";
import { LoginPage } from "./pages/LoginPage";
import { DashboardPage } from "./pages/DashboardPage";
import { BillingPage } from "./pages/BillingPage";
import { ShopsPage } from "./pages/ShopsPage";
import { PayoutsPage } from "./pages/PayoutsPage";
import { OpsPage } from "./pages/OpsPage";
import { LogsPage } from "./pages/LogsPage";
import { UsersPage } from "./pages/UsersPage";
import { ApiKeysPage } from "./pages/ApiKeysPage";
import { PaymentChannelsPage } from "./pages/PaymentChannelsPage";
import { RiskPage } from "./pages/RiskPage";
import { WorkflowGovernancePage } from "./pages/WorkflowGovernancePage";
import { EvalPage } from "./pages/EvalPage";
import { CommerceBlogPage } from "./pages/CommerceBlogPage";
import { CommerceContentPage } from "./pages/CommerceContentPage";
import { CommerceCouponsPage } from "./pages/CommerceCouponsPage";
import { CommerceOrdersPage } from "./pages/CommerceOrdersPage";
import { CommerceProductsPage } from "./pages/CommerceProductsPage";
import { CommerceCategoriesPage } from "./pages/CommerceCategoriesPage";
import { ConfigPage } from "./pages/ConfigPage";
import { SandboxesPage } from "./pages/SandboxesPage";
import { McpPage } from "./pages/McpPage";
import { MembersPage } from "./pages/MembersPage";
import { RunsPage } from "./pages/RunsPage";
import { WorkflowRunsPage } from "./pages/WorkflowRunsPage";
import { WorkflowEditorPage } from "./pages/WorkflowEditorPage";
import { AuditPage } from "./pages/AuditPage";
import { AnnotationPage } from "./pages/AnnotationPage";
import { PlaybooksPage } from "./pages/PlaybooksPage";
import { RsiPage } from "./pages/RsiPage";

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
        <Route path="/shops" element={<ShopsPage />} />
        <Route path="/payouts" element={<PayoutsPage />} />
        <Route path="/billing" element={<BillingPage />} />
        <Route path="/ops" element={<OpsPage />} />
        <Route path="/logs" element={<LogsPage />} />
        <Route path="/audit" element={<AuditPage />} />
        <Route path="/users" element={<UsersPage />} />
        <Route path="/api-keys" element={<ApiKeysPage />} />
        <Route path="/payments" element={<PaymentChannelsPage />} />
        <Route path="/risk" element={<RiskPage />} />
        <Route path="/workflow-governance" element={<WorkflowGovernancePage />} />
        <Route path="/eval" element={<EvalPage />} />
        <Route path="/eval/:suiteKey" element={<EvalPage />} />
        <Route path="/playbooks" element={<PlaybooksPage />} />
        <Route path="/rsi" element={<RsiPage />} />
        <Route path="/config" element={<ConfigPage />} />
        <Route path="/sandboxes" element={<SandboxesPage />} />
        <Route path="/mcp" element={<McpPage />} />
        <Route path="/members" element={<MembersPage />} />
        <Route path="/runs" element={<RunsPage />} />
        <Route path="/workflow-runs" element={<WorkflowRunsPage />} />
        <Route path="/annotation" element={<AnnotationPage />} />
        <Route path="/workflows/:workflowId/edit" element={<WorkflowEditorPage />} />
        <Route path="/commerce/products" element={<CommerceProductsPage />} />
        <Route path="/commerce/categories" element={<CommerceCategoriesPage />} />
        <Route path="/commerce/orders" element={<CommerceOrdersPage />} />
        <Route path="/commerce/coupons" element={<CommerceCouponsPage />} />
        <Route path="/commerce/content" element={<CommerceContentPage />} />
        <Route path="/commerce/blog" element={<CommerceBlogPage />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}
