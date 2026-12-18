import { useEffect, useLayoutEffect, useState, lazy, Suspense, useRef, type ReactNode } from "react";
import {
  BrowserRouter,
  Routes,
  Route,
  useLocation,
  useNavigationType,
  Outlet,
  Navigate,
} from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { ROUTER_BASENAME } from "@/lib/base";
import { I18nProvider, useI18n } from "@/i18n";
import { CartProvider, useCart } from "@/state/cart";
import { UIProvider } from "@/state/ui";
import { useUI } from "@/state/ui";
import { GlobalSeo } from "@/seo/useSeo";
import { Header, Footer, CartDrawer, MockBadge } from "@/components/layout";
import { ScrollProgress } from "@/components/ScrollProgress";
import { Spinner } from "@/components/ui";
import { HomePage } from "@/components/home";
import { singleStoreRedirect, STORE_SLUG } from "@/lib/single-store";
import { useShopping } from "@/state/shopping";
import { AnnouncementBar, CmsPage } from "@/components/content";
import { ConfiguredStorefront, StorefrontPreviewFrame, usePublishedStorefront } from "@/storefront/content";
import { trackShopEvent } from "@/lib/analytics";
import { pageViewNavigationId, shouldTrackPageView } from "@/lib/page-view-tracker";
import { useAnalyticsConsent } from "@/state/analytics-consent";
import { SupportWidget } from "@/components/SupportWidget";
import { AnalyticsConsentPreferences } from "@/components/AnalyticsConsentPreferences";
import { useStorefrontTheme } from "@/api/hooks";

// 路由级代码分割：除首屏 HomePage 外全部按需加载，首屏 JS 体积显著下降。
const ShopPage = lazy(() => import("@/pages/shop").then((m) => ({ default: m.ShopPage })));
const CatalogAdminPage = lazy(() => import("@/pages/CatalogAdminPage").then(m=>({default:m.CatalogAdminPage})));
const ShopPolicyPage = lazy(() => import("@/pages/ShopPolicyPage").then((m) => ({ default: m.ShopPolicyPage })));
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

function BrowseScrollRestoration() {
  const { key, pathname, search } = useLocation();
  const action = useNavigationType();
  const positions = useRef(new Map<string, number>());
  const previousPath = useRef(pathname);
  useLayoutEffect(() => {
    const original = history.scrollRestoration;
    history.scrollRestoration = "manual";
    return () => { history.scrollRestoration = original; };
  }, []);
  useLayoutEffect(() => {
    const listing = /^\/(?:search|shop|c|sale)?(?:\/|$)/.test(pathname);
    const restore = action === "POP" ? positions.current.get(key) : undefined;
    const reset = previousPath.current !== pathname || (listing && action === "PUSH");
    previousPath.current = pathname;
    const remember = () => {
      if (!listing) return;
      const cache = positions.current;
      cache.set(key, window.scrollY);
      if (cache.size > 50) cache.delete(cache.keys().next().value!);
    };
    // Lazy routes and a cold query can temporarily render a short loading view.
    // Stop retrying as soon as the shopper takes control of the scroll position.
    let observer: ResizeObserver | undefined;
    const stop = () => observer?.disconnect();
    const scroll = () => {
      window.scrollTo({ top: restore ?? 0, behavior: "instant" });
      if (window.scrollY >= (restore ?? 0) - 1) stop();
    };
    if (restore && typeof ResizeObserver !== "undefined") {
      observer = new ResizeObserver(scroll);
      observer.observe(document.getElementById("shop-main") ?? document.body);
    }
    if (restore !== undefined || reset) scroll();
    const timer = window.setTimeout(stop, 5000);
    window.addEventListener("wheel", stop, { passive: true });
    window.addEventListener("touchstart", stop, { passive: true });
    window.addEventListener("keydown", stop);
    window.addEventListener("scroll", remember, { passive: true });
    return () => {
      window.clearTimeout(timer);
      stop();
      window.removeEventListener("wheel", stop);
      window.removeEventListener("touchstart", stop);
      window.removeEventListener("keydown", stop);
      window.removeEventListener("scroll", remember);
    };
  }, [key, pathname, search, action]);
  return null;
}

const sentPageViewNavigations = new Set<string>();

function PageViewTracker() {
  const location = useLocation();
  const { consent } = useAnalyticsConsent();
  const { cartOpen } = useUI();
  const { count } = useCart();
  const drawerViewed = useRef(false);
  useEffect(() => {
    if (!cartOpen) { drawerViewed.current = false; return; }
    if (consent !== "granted" || !count || drawerViewed.current || isStorefrontPreviewFrame) return;
    drawerViewed.current = true;
    trackShopEvent("page_view", { placement: "cart_drawer" });
  }, [cartOpen, consent, count]);
  useEffect(() => {
    if (isStorefrontPreviewFrame || singleStoreRedirect(location) || (location.pathname === "/cart" && !count)) return;
    const navigationId = pageViewNavigationId(location.key, location.pathname);
    if (!shouldTrackPageView(consent, navigationId, sentPageViewNavigations)) return;
    sentPageViewNavigations.add(navigationId);
    trackShopEvent("page_view");
  }, [consent, location, count]);
  return null;
}

function StorefrontTheme() {
  const { data, isError } = useStorefrontTheme();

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

  // Storefront decoration is optional. A transient theme request failure must
  // never be presented as a page failure or interrupt the buying journey.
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

function ShopfrontStateProviders({ children }: { children: ReactNode }) {
  return (
    <I18nProvider>
      <CartProvider>
        <UIProvider>{children}</UIProvider>
      </CartProvider>
    </I18nProvider>
  );
}

function StoreHome() {
  const { country } = useShopping();
  const { lang } = useI18n();
  const theme = useStorefrontTheme();
  const configured = theme.isSuccess && theme.data.site !== null;
  const page = usePublishedStorefront(STORE_SLUG, country, lang, configured);
  const modules = page.data?.modules;
  if (theme.isPending || (configured && page.isPending)) return <RouteFallback />;
  if (!configured) return <HomePage />;
  if (page.isError || !Array.isArray(modules) || !modules.some(m => m.visibility?.enabled !== false)) {
    return <HomePage />;
  }
  return <ConfiguredStorefront page={page} />;
}

function Layout() {
  const location = useLocation();
  const { pathname } = location;
  const { t } = useI18n();
  const action = useNavigationType();
  const previousPath = useRef(pathname);
  const { cartOpen } = useUI();
  const isCheckout = /^\/checkout\/?$/.test(pathname);
  const safeUtilitySurface = cartOpen || pathname === "/cart" || isCheckout;
  const mainRef = useRef<HTMLElement>(null);
  useEffect(() => {
    if (previousPath.current === pathname) return;
    previousPath.current = pathname;
    // Same-page filters retain their controls. History and fragment navigation
    // keep their own scroll target instead of jumping to the start of the page.
    if (action !== "POP" && !location.hash && !cartOpen) {
      mainRef.current?.focus({ preventScroll: true });
    }
  }, [action, pathname, location.hash, cartOpen]);
  const redirect = singleStoreRedirect(location);
  if (redirect) return <Navigate to={redirect} replace />;
  return (
    <div className="flex min-h-screen flex-col">
      <a href="#shop-main" className="skip-to-content" onClick={event => {
        event.preventDefault();
        mainRef.current?.focus({ preventScroll: true });
        mainRef.current?.scrollIntoView({ block: "start", behavior: "instant" });
      }}>{t("a11y.skipToContent")}</a>
      <ScrollProgress />
      <MockBadge />
      {!isCheckout && <AnnouncementBar />}
      <StorefrontTheme />
      <Header />
      <CartDrawer fallbackFocusRef={mainRef} />
      <div className={["shop-global-utilities", isCheckout && "shop-global-utilities-checkout", safeUtilitySurface && "shop-global-utilities-safe"].filter(Boolean).join(" ")}>
        <SupportWidget />
        <AnalyticsConsentPreferences />
      </div>
      <main ref={mainRef} id="shop-main" tabIndex={-1} className="flex-1">
        <Suspense fallback={<RouteFallback />}>
          <Outlet />
        </Suspense>
      </main>
      <Footer />
    </div>
  );
}

const isStorefrontPreviewFrame = typeof window !== "undefined" && !!window.__MAP_STOREFRONT_PREVIEW__;
const routerBasename = isStorefrontPreviewFrame ? "/" : ROUTER_BASENAME;

export default function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <BrowserRouter basename={routerBasename}>
        <ShopfrontStateProviders>
              <GlobalSeo />
              <BrowseScrollRestoration />
              <PageViewTracker />
              <Routes>
                <Route element={<Layout />}>
                  <Route path="/" element={<StoreHome />} />
                  <Route path="/messages" element={<div className="min-h-[60vh]" />} />
                  <Route path="/shop" element={<ShopPage />} />
                  <Route path="/returns" element={<ShopPolicyPage />} />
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
        </ShopfrontStateProviders>
      </BrowserRouter>
    </QueryClientProvider>
  );
}
