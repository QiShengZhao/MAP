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
        <Route path="/users" element={<UsersPage />} />
        <Route path="/api-keys" element={<ApiKeysPage />} />
        <Route path="/payments" element={<PaymentChannelsPage />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}
