import { lazy, Suspense } from "react";
import { CommerceRedirect } from "./pages/CommerceRedirect";
import { Navigate, Route, Routes } from "react-router-dom";
import { Button, useAuth } from "@thor/shared";
import { Layout } from "./components/Layout";
import { LoginPage } from "./pages/LoginPage";
import { DashboardPage } from "./pages/DashboardPage";
import { ShopsPage } from "./pages/ShopsPage";
import { PayoutsPage } from "./pages/PayoutsPage";
import { OpsPage } from "./pages/OpsPage";
import { LogsPage } from "./pages/LogsPage";
import { UsersPage } from "./pages/UsersPage";
import { PaymentChannelsPage } from "./pages/PaymentChannelsPage";
import { AuditPage } from "./pages/AuditPage";

const MarketplaceScreen = lazy(() => import("./pages/MarketplaceScreen").then(m => ({ default: m.MarketplaceScreen })));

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
        <Route path="/screen" element={<Suspense fallback={<p className="p-8">正在加载大屏…</p>}><MarketplaceScreen /></Suspense>} />
        <Route path="/shops" element={<ShopsPage />} />
        <Route path="/payouts" element={<PayoutsPage />} />
        <Route path="/ops" element={<OpsPage />} />
        <Route path="/logs" element={<LogsPage />} />
        <Route path="/audit" element={<AuditPage />} />
        <Route path="/users" element={<UsersPage />} />
        <Route path="/payments" element={<PaymentChannelsPage />} />
        <Route path="/commerce/products" element={<CommerceRedirect />} />
        <Route path="/commerce/categories" element={<CommerceRedirect />} />
        <Route path="/commerce/orders" element={<CommerceRedirect />} />
        <Route path="/commerce/coupons" element={<CommerceRedirect />} />
        <Route path="/commerce/content" element={<CommerceRedirect />} />
        <Route path="/commerce/blog" element={<CommerceRedirect />} />
        <Route path="*" element={<Navigate to="/" replace />} />
      </Route>
    </Routes>
  );
}
