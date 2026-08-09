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

function NoAdminNotice() {
  const { session, logout } = useAuth();
  return (
    <div className="flex min-h-full flex-col items-center justify-center gap-4 p-8 text-center">
      <div className="flex h-12 w-12 items-center justify-center rounded-xl bg-err/20 text-2xl">
        ⛔
      </div>
      <h1 className="text-2xl font-semibold">无管理员权限</h1>
      <p className="max-w-md text-sm text-dim">
        当前账号（{session?.userEmail ?? "未知用户"}）不是租户管理员，无法进入管理后台。
        请联系租户所有者授予 admin 角色。
      </p>
      <Button variant="ghost" onClick={logout} className="mt-2">
        退出登录
      </Button>
    </div>
  );
}

export function App() {
  const { session, isAdmin } = useAuth();

  if (!session) {
    return (
      <Routes>
        <Route path="/login" element={<LoginPage />} />
        <Route path="*" element={<Navigate to="/login" replace />} />
      </Routes>
    );
  }

  if (!isAdmin) {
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
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}
