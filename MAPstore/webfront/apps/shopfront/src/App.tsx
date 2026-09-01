import { useEffect, lazy, Suspense } from "react";
import {
  BrowserRouter,
  Routes,
  Route,
  useLocation,
  Outlet,
} from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ROUTER_BASENAME } from "@/lib/base";
import { I18nProvider } from "@/i18n";
import { CartProvider } from "@/state/cart";
import { UIProvider } from "@/state/ui";
import { GlobalSeo } from "@/seo/useSeo";
import { Header, Footer, CartDrawer, MockBadge } from "@/components/layout";
import { ScrollProgress } from "@/components/ScrollProgress";
import { Spinner } from "@/components/ui";
import { HomePage } from "@/components/home";
import { AnnouncementBar, CmsPage } from "@/components/content";
import { trackShopEvent } from "@/lib/analytics";
import { shopApi } from "@/api/client";

// 路由级代码分割：除首屏 HomePage 外全部按需加载，首屏 JS 体积显著下降。
const ShopPage = lazy(() => import("@/pages/shop").then((m) => ({ default: m.ShopPage })));
const MerchantShopPage = lazy(() => import("@/pages/ShopPage").then((m) => ({ default: m.ShopPage })));
const CategoryPage = lazy(() => import("@/pages/shop").then((m) => ({ default: m.CategoryPage })));
const ProductPage = lazy(() => import("@/pages/shop").then((m) => ({ default: m.ProductPage })));
const CartPage = lazy(() => import("@/pages/shop").then((m) => ({ default: m.CartPage })));
const CheckoutPage = lazy(() => import("@/pages/shop").then((m) => ({ default: m.CheckoutPage })));
const SearchPage = lazy(() => import("@/pages/shop").then((m) => ({ default: m.SearchPage })));
const AccountPage = lazy(() => import("@/pages/shop").then((m) => ({ default: m.AccountPage })));
const OrdersPage = lazy(() => import("@/pages/shop").then((m) => ({ default: m.OrdersPage })));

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

function PageViewTracker() {
  const { pathname } = useLocation();
  useEffect(() => {
    trackShopEvent("page_view");
  }, [pathname]);
  return null;
}

function StorefrontTheme() {
  useEffect(() => {
    let alive = true;
    shopApi.getStorefrontTheme().then((data) => {
      if (!alive || !data?.theme) return;
      const root = document.documentElement;
      const theme = data.theme as Record<string, string>;
      if (theme.primary) root.style.setProperty("--theme-primary", theme.primary);
      if (theme.font) root.style.setProperty("--theme-font", theme.font);
      if (theme.radius) root.style.setProperty("--theme-radius", theme.radius);
    }).catch(() => undefined);
    return () => { alive = false; };
  }, []);
  return null;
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
      <Header />
      <CartDrawer />
      <main className="flex-1">
        <Suspense fallback={<RouteFallback />}>
          <Outlet />
        </Suspense>
      </main>
      <Footer />
    </div>
  );
}

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <I18nProvider>
        <CartProvider>
          <UIProvider>
            <BrowserRouter basename={ROUTER_BASENAME}>
              <GlobalSeo />
              <StorefrontTheme />
              <ScrollToTop />
              <PageViewTracker />
              <Routes>
                <Route element={<Layout />}>
                  <Route path="/" element={<HomePage />} />
                  <Route path="/shop" element={<ShopPage />} />
                  <Route path="/shop/:slug" element={<MerchantShopPage />} />
                  <Route path="/c/:slug" element={<CategoryPage />} />
                  <Route path="/product/:slug" element={<ProductPage />} />
                  <Route path="/cart" element={<CartPage />} />
                  <Route path="/checkout" element={<CheckoutPage />} />
                  <Route path="/search" element={<SearchPage />} />
                  <Route path="/account" element={<AccountPage />} />
                  <Route path="/orders" element={<OrdersPage />} />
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
                  <Route path="*" element={<NotFoundPage />} />
                </Route>
              </Routes>
            </BrowserRouter>
          </UIProvider>
        </CartProvider>
      </I18nProvider>
    </QueryClientProvider>
  );
}
