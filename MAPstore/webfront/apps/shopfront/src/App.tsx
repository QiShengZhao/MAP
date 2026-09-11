import { useEffect, useState, lazy, Suspense } from "react";
import {
  BrowserRouter,
  Routes,
  Route,
  useLocation,
  Outlet,
} from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ROUTER_BASENAME } from "@/lib/base";
import { I18nProvider, useI18n } from "@/i18n";
import { CartProvider } from "@/state/cart";
import { UIProvider } from "@/state/ui";
import { GlobalSeo } from "@/seo/useSeo";
import { Header, Footer, CartDrawer, MockBadge } from "@/components/layout";
import { ScrollProgress } from "@/components/ScrollProgress";
import { Spinner } from "@/components/ui";
import { HomePage } from "@/components/home";
import { AnnouncementBar, CmsPage } from "@/components/content";
import { StorefrontPreviewFrame } from "@/storefront/content";
import { trackShopEvent } from "@/lib/analytics";
import { pageViewNavigationId, shouldTrackPageView } from "@/lib/page-view-tracker";
import { useAnalyticsConsent } from "@/state/analytics-consent";
import { SupportWidget } from "@/components/SupportWidget";
import { AnalyticsConsentPreferences } from "@/components/AnalyticsConsentPreferences";
import { ShopApiError } from "@/api/client";
import { useStorefrontTheme } from "@/api/hooks";

// 路由级代码分割：除首屏 HomePage 外全部按需加载，首屏 JS 体积显著下降。
const ShopPage = lazy(() => import("@/pages/shop").then((m) => ({ default: m.ShopPage })));
const CatalogAdminPage = lazy(() => import("@/pages/CatalogAdminPage").then(m=>({default:m.CatalogAdminPage})));
const MerchantsPage = lazy(() => import("@/pages/MerchantsPage").then(m => ({ default: m.MerchantsPage })));
const MerchantShopPage = lazy(() => import("@/pages/ShopPage").then((m) => ({ default: m.ShopPage })));
const ShopPolicyPage = lazy(() => import("@/pages/ShopPolicyPage").then((m) => ({ default: m.ShopPolicyPage })));
const ShopJournalPage = lazy(() => import("@/pages/ShopJournalPage").then((m) => ({ default: m.ShopJournalPage })));
const CategoryPage = lazy(() => import("@/pages/shop").then((m) => ({ default: m.CategoryPage })));
const ProductPage = lazy(() => import("@/pages/shop").then((m) => ({ default: m.ProductPage })));
const ComparePage = lazy(() => import("@/pages/shop").then((m) => ({ default: m.ComparePage })));
const CartPage = lazy(() => import("@/pages/shop").then((m) => ({ default: m.CartPage })));
const CheckoutPage = lazy(() => import("@/pages/shop").then((m) => ({ default: m.CheckoutPage })));
const SearchPage = lazy(() => import("@/pages/shop").then((m) => ({ default: m.SearchPage })));
const AccountPage = lazy(() => import("@/pages/shop").then((m) => ({ default: m.AccountPage })));
const OrdersPage = lazy(() => import("@/pages/shop").then((m) => ({ default: m.OrdersPage })));
const OrderDetailPage = lazy(() => import("@/pages/shop").then((m) => ({ default: m.OrderDetailPage })));

const AboutPage = lazy(() => import("@/pages/content").then((m) => ({ default: m.AboutPage })));
const ContactPage = lazy(() => import("@/pages/content").then((m) => ({ default: m.ContactPage })));
const EmailPreferencesPage = lazy(() => import("@/pages/content").then((m) => ({ default: m.EmailPreferencesPage })));
const FaqPage = lazy(() => import("@/pages/content").then((m) => ({ default: m.FaqPage })));
const PolicyPage = lazy(() => import("@/pages/content").then((m) => ({ default: m.PolicyPage })));
const CoveragePage = lazy(() => import("@/pages/content").then((m) => ({ default: m.CoveragePage })));
const TutorialsPage = lazy(() => import("@/pages/content").then((m) => ({ default: m.TutorialsPage })));
const ReferPage = lazy(() => import("@/pages/content").then((m) => ({ default: m.ReferPage })));
const KitsPage = lazy(() => import("@/pages/content").then((m) => ({ default: m.KitsPage })));
const SalePage = lazy(() => import("@/pages/content").then((m) => ({ default: m.SalePage })));
const WishlistPage = lazy(() => import("@/pages/content").then((m) => ({ default: m.WishlistPage })));
const ReviewsPage = lazy(() => import("@/pages/content").then((m) => ({ default: m.ReviewsPage })));
const BlogPage = lazy(() => import("@/pages/content").then((m) => ({ default: m.BlogPage })));
const BlogArticlePage = lazy(() => import("@/pages/content").then((m) => ({ default: m.BlogArticlePage })));
const NotFoundPage = lazy(() => import("@/pages/content").then((m) => ({ default: m.NotFoundPage })));

const queryClient = new QueryClient({
  defaultOptions: { queries: { refetchOnWindowFocus: false, retry: 1 } },
});

function ScrollToTop() {
  const { pathname } = useLocation();
  useEffect(() => {
    window.scrollTo(0, 0);
  }, [pathname]);
  return null;
}

const sentPageViewNavigations = new Set<string>();

function PageViewTracker() {
  const location = useLocation();
  const { consent } = useAnalyticsConsent();
  useEffect(() => {
    const navigationId = pageViewNavigationId(location.key, location.pathname);
    if (!shouldTrackPageView(consent, navigationId, sentPageViewNavigations)) return;
    sentPageViewNavigations.add(navigationId);
    trackShopEvent("page_view");
  }, [consent, location.key, location.pathname]);
  return null;
}

function StorefrontTheme() {
  const { data, error, isError, isFetching, refetch } = useStorefrontTheme();
  const { t } = useI18n();
  const [dismissed, setDismissed] = useState(false);

  useEffect(() => {
    const root = document.documentElement;
    const clear = () => {
      root.style.removeProperty("--theme-primary");
      root.style.removeProperty("--theme-font");
      root.style.removeProperty("--theme-radius");
    };
    if (isError || !data?.theme) {
      clear();
      return;
    }
    clear();
    const theme = data.theme;
    if (theme.primary) root.style.setProperty("--theme-primary", theme.primary);
    if (theme.font) root.style.setProperty("--theme-font", theme.font);
    if (theme.radius) root.style.setProperty("--theme-radius", theme.radius);
  }, [data, isError]);

  if (!isError) return null;
  const status = error instanceof ShopApiError ? error.status : undefined;
  const detail = error instanceof Error ? error.message : t("common.loadError");
  const retry = () => {
    setDismissed(false);
    refetch();
  };
  if (dismissed) {
    return (
      <div className="border-b border-amber-300 bg-amber-50 px-3 py-1.5 text-center text-xs text-amber-950" data-status="theme-base">
        <button type="button" className="underline decoration-amber-700 underline-offset-2 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-amber-800" onClick={() => setDismissed(false)} aria-label={t("common.loadError")}>
          {t("common.loadError")}
        </button>
      </div>
    );
  }
  return (
    <div className="border-b border-amber-300 bg-amber-50 px-3 py-2 text-sm text-amber-950" role="status" aria-live="polite" data-status={status === 404 ? "theme-unavailable" : "theme-error"}>
      <div className="mx-auto flex max-w-7xl flex-wrap items-center justify-center gap-x-3 gap-y-1">
        <span title={detail}>{t("common.loadError")}</span>
        <div className="flex items-center gap-2">
          <button type="button" className="rounded border border-amber-700 px-2 py-1 font-medium hover:bg-amber-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-amber-800 disabled:opacity-60" onClick={retry} disabled={isFetching}>
            {t("common.retry")}
          </button>
          <button type="button" className="rounded px-2 py-1 hover:bg-amber-100 focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-amber-800" onClick={() => setDismissed(true)} aria-label={t("common.close")}>
            {t("common.close")}
          </button>
        </div>
      </div>
    </div>
  );
}

// 懒加载路由切换时的兜底骨架，避免布局抖动（CLS）
function RouteFallback() {
  return (
    <div className="flex min-h-[60vh] items-center justify-center">
      <Spinner />
    </div>
  );
}

function Layout() {
  return (
    <div className="flex min-h-screen flex-col">
      <ScrollProgress />
      <MockBadge />
      <AnnouncementBar />
      <StorefrontTheme />
      <Header />
      <CartDrawer />
      <main className="flex-1">
        <Suspense fallback={<RouteFallback />}>
          <Outlet />
        </Suspense>
      </main>
      <Footer />
      <SupportWidget />
      <AnalyticsConsentPreferences />
    </div>
  );
}

const isStorefrontPreviewFrame = typeof window !== "undefined" && !!window.__MAP_STOREFRONT_PREVIEW__;
const routerBasename = isStorefrontPreviewFrame ? "/" : ROUTER_BASENAME;

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <I18nProvider>
        <CartProvider>
          <UIProvider>
            <BrowserRouter basename={routerBasename}>
              <GlobalSeo />
              <ScrollToTop />
              <PageViewTracker />
              <Routes>
                <Route element={<Layout />}>
                  <Route path="/" element={<HomePage />} />
                  <Route path="/messages" element={<div className="min-h-[60vh]" />} />
                  <Route path="/shop" element={<ShopPage />} />
                  <Route path="/shops" element={<MerchantsPage />} />
                  <Route path="/shop/:slug" element={<MerchantShopPage />} />
                  <Route path="/shop/:slug/policy/returns" element={<ShopPolicyPage />} />
                  <Route path="/shop/:slug/journal" element={<ShopJournalPage />} />
                  <Route path="/shop/:slug/journal/:article" element={<ShopJournalPage />} />
                  <Route path="/c/:slug" element={<CategoryPage />} />
                  <Route path="/product/:slug" element={<ProductPage />} />
                  <Route path="/compare" element={<ComparePage />} />
                  <Route path="/cart" element={<CartPage />} />
                  <Route path="/checkout" element={<CheckoutPage />} />
                  <Route path="/search" element={<SearchPage />} />
                  <Route path="/catalog-admin" element={<CatalogAdminPage />} />
                  <Route path="/account" element={<AccountPage />} />
                  <Route path="/orders" element={<OrdersPage />} />
                  <Route path="/orders/:orderId" element={<OrderDetailPage />} />
                  <Route path="/about" element={<AboutPage />} />
                  <Route path="/contact" element={<ContactPage />} />
                  <Route path="/email-preferences" element={<EmailPreferencesPage />} />
                  <Route path="/faq" element={<FaqPage />} />
                  <Route path="/policy/:slug" element={<PolicyPage />} />
                  <Route path="/coverage" element={<CoveragePage />} />
                  <Route path="/tutorials" element={<TutorialsPage />} />
                  <Route path="/refer" element={<ReferPage />} />
                  <Route path="/kits" element={<KitsPage />} />
                  <Route path="/sale" element={<SalePage />} />
                  <Route path="/wishlist" element={<WishlistPage />} />
                  <Route path="/reviews" element={<ReviewsPage />} />
                  <Route path="/journal" element={<BlogPage />} />
                  <Route path="/journal/:slug" element={<BlogArticlePage />} />
                  <Route path="/pages/:handle" element={<CmsPage />} />
                  <Route path="*" element={isStorefrontPreviewFrame ? <StorefrontPreviewFrame /> : <NotFoundPage />} />
                </Route>
              </Routes>
            </BrowserRouter>
          </UIProvider>
        </CartProvider>
      </I18nProvider>
    </QueryClientProvider>
  );
}
