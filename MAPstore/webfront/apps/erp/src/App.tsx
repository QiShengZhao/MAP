import { lazy, Suspense, useEffect } from "react";
import { Link, Navigate, Outlet, Route, Routes, useLocation } from "react-router-dom";
import { useCommerceAuth as useAuth } from "./commerceAuth";
import { trackPageView } from "./lib/analytics";
import { PageErrorBoundary } from "./components/PageErrorBoundary";
import { Layout } from "./components/Layout";
import { LegacyWorkspaceRedirect } from "./components/LegacyWorkspaceRedirect";
import { canAccessErpPermission, canAccessErpRoute, ERP_LEGACY_ROUTE_COMPAT } from "./navigation";
import { canEditOwnStorefront } from "./storefront/permissions";

// Keep the shell, session guard, and redirect rules in the entry chunk. Each
// operational screen is independently fetched only after its route matches.
const SettingsPage = lazy(() => import("./pages/SettingsPage").then(({ SettingsPage }) => ({ default: SettingsPage })));
const LoginPage = lazy(() => import("./pages/LoginPage").then(({ LoginPage }) => ({ default: LoginPage })));
const OperationsScreen = lazy(() => import("./pages/OperationsScreen").then(m => ({ default: m.OperationsScreen })));
const DashboardPage = lazy(() => import("./pages/DashboardPage").then(({ DashboardPage }) => ({ default: DashboardPage })));
const SourcingPage = lazy(() => import("./pages/SourcingPage").then(({ SourcingPage }) => ({ default: SourcingPage })));
const StockPage = lazy(() => import("./pages/StockPage").then(({ StockPage }) => ({ default: StockPage })));
const LogisticsPage = lazy(() => import("./pages/LogisticsPage").then(({ LogisticsPage }) => ({ default: LogisticsPage })));
const CustomerPage = lazy(() => import("./pages/CustomerPage").then(({ CustomerPage }) => ({ default: CustomerPage })));
const StorePage = lazy(() => import("./pages/StorePage").then(({ StorePage }) => ({ default: StorePage })));
const StorefrontEditorPage = lazy(() => import("./pages/StorefrontEditorPage").then(({ StorefrontEditorPage }) => ({ default: StorefrontEditorPage })));
const ExceptionCenterPage = lazy(() => import("./pages/ExceptionCenterPage").then(({ ExceptionCenterPage }) => ({ default: ExceptionCenterPage })));
const FulfillmentPdaPage = lazy(() => import("./pages/FulfillmentPdaPage").then(({ FulfillmentPdaPage }) => ({ default: FulfillmentPdaPage })));
const MarketingPage = lazy(() => import("./pages/MarketingPage").then(({ MarketingPage }) => ({ default: MarketingPage })));


const OrderCenterPage = lazy(() => import("./pages/OrderCenterPage").then(m => ({ default: m.OrderCenterPage })));

const InsightsPage = lazy(() => import("./pages/InsightsPage").then(m => ({ default: m.InsightsPage })));
const ToolsPage = lazy(() => import("./pages/ToolsPage").then(m => ({ default: m.ToolsPage })));

function WorkspaceRoute() {
  const { session } = useAuth();
  const { pathname } = useLocation();
  const canOpenOwnStorefrontEditor = pathname === "/store/design" && canEditOwnStorefront(session);
  return session && (canOpenOwnStorefrontEditor || canAccessErpRoute(pathname, session.role, session.isPlatformAdmin)) ? <Outlet /> : <Navigate to="/" replace />;
}

function PageLoadingFallback() {
  return (
    <div aria-busy="true" aria-live="polite" className="flex min-h-48 items-center justify-center text-sm text-dim" role="status">
      正在加载页面…
    </div>
  );
}

function DeferredOutlet() {
  const location = useLocation();
  return (
    <PageErrorBoundary key={location.pathname + location.search}>
    <Suspense fallback={<PageLoadingFallback />}>
      <Outlet />
    </Suspense>
    </PageErrorBoundary>
  );
}

function usePageTracking() {
  const { api, session, isPlatformAdmin } = useAuth();
  const location = useLocation();
  useEffect(() => {
    if (session && !isPlatformAdmin) trackPageView(api);
  }, [api, session?.tenantId, isPlatformAdmin, location.pathname]);
}

function RoleRoute({ permission }: { permission: string }) {
  const { session } = useAuth();
  return session && canAccessErpPermission(permission, session.role, session.isPlatformAdmin)
    ? <Outlet />
    : <Navigate to="/" replace />;
}

function ErpHome() {
  const { isPlatformAdmin } = useAuth();
  if (!isPlatformAdmin) return <DashboardPage />;
  return <div className="space-y-6 p-6"><h1 className="text-2xl font-semibold">平台管理工作台</h1><p className="text-dim">审核商家商品、维护公共内容、查看全平台订单并处理平台客服。店铺经营请使用独立的自营或商户账号。</p><div className="grid gap-4 sm:grid-cols-2">{[
    ["商家与自营商城", "/store?tab=shops"], ["Commerce 用户", "/store?tab=users"],
    ["支付通道", "/store?tab=payments"], ["提现管理", "/store?tab=payouts"],
    ["商品审核", "/stock?tab=review"], ["公共分类", "/stock?tab=categories"],
    ["全平台订单", "/orders?tab=platform"], ["平台客服", "/customers?tab=support"],
    ["公共内容", "/store?tab=content"],
  ].map(([label, to]) => <Link key={to} to={to} className="rounded-xl border border-border bg-panel p-5 hover:border-accent">{label} →</Link>)}</div></div>;
}

export function App() {
  const { session } = useAuth();
  usePageTracking();
  const location = useLocation();
  const returnTo = location.state?.returnTo;
  const loginDestination = typeof returnTo === "string" && returnTo.startsWith("/") && !returnTo.startsWith("//") && !returnTo.startsWith("/login") ? returnTo : "/";

  if (!session) {
    return (
      <Suspense fallback={<PageLoadingFallback />}>
        <Routes>
          <Route path="/login" element={<LoginPage />} />
          <Route path="*" element={<Navigate to="/login" state={{ returnTo: location.pathname + location.search + location.hash }} replace />} />
        </Routes>
      </Suspense>
    );
  }

  return (
    <Routes>
      <Route path="/login" element={<Navigate to={loginDestination} replace />} />
      <Route element={<Layout />}>
        <Route element={<DeferredOutlet />}>
          {Object.keys(ERP_LEGACY_ROUTE_COMPAT).map(path => <Route key={path} path={path} element={<LegacyWorkspaceRedirect />} />)}
          <Route path="/settings" element={<SettingsPage />} />
          <Route element={<WorkspaceRoute />}>
            <Route path="/" element={<ErpHome />} />
            <Route path="/exceptions" element={<ExceptionCenterPage />} />
            <Route path="/stock" element={<StockPage />} />
            <Route path="/sourcing" element={<SourcingPage />} />
            <Route path="/orders" element={<OrderCenterPage />} />
            <Route path="/logistics" element={<LogisticsPage />} />
            <Route path="/customers" element={<CustomerPage />} />
            <Route path="/marketing" element={<MarketingPage />} />
            <Route path="/store" element={<StorePage />} />
            <Route path="/store/design" element={<StorefrontEditorPage />} />
            <Route path="/stats" element={<InsightsPage />} />
            <Route path="/screen" element={<OperationsScreen />} />
            <Route path="/tools" element={<ToolsPage />} />
          </Route>
          <Route element={<RoleRoute permission="erp.fulfillment" />}>
            <Route path="/fulfillment-pda" element={<FulfillmentPdaPage />} />
          </Route>
          <Route path="*" element={<Navigate to="/" replace />} />
        </Route>
      </Route>
    </Routes>
  );
}
