import { supportLink } from "@/api/support";
import { SaleDelivery } from "@/components/sale-delivery";
import { variantText } from "@/lib/variant-text";
import { useState, useEffect, useRef, type ReactNode } from "react";
import { useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { Link, useLocation, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useI18n } from "@/i18n";
import { STOREFRONT_MARKETS } from "@/i18n/markets";
import { useCart } from "@/state/cart";
import { useCartSeller } from "@/state/cart-seller";
import { CartGroupHeading, CartLines } from "@/components/cart-lines";
import { shouldTrackCurrentProductView, trackFunnel } from "@/api/track";
import { useUI } from "@/state/ui";
import { useSeo } from "@/seo/useSeo";
import { pageUrl } from "@/seo/site";
import { buildProductLd, buildBreadcrumbLd } from "@/seo/schema";
import {
  useMarketplaceProducts, useAskProductQuestion, useCategories, useCreateReview, useProduct, useProducts, useSellerShop,
  useProductQa, useReviewableItems, useReviews, useSession, useWishlist, useSavedSearches, useSavedSearchMutations,
} from "@/api/hooks";
import { shopApi, ShopApiError } from "@/api/client";
import { guestOrderStore } from "@/api/session";
import type { CheckoutResult, OrderDetail, OrderSummary, Product, ProductListResult } from "@/api/types";
import { cn } from "@/lib/cn";
import { analyticsSessionId, trackShopEvent } from "@/lib/analytics";
import { money } from "@/lib/format";
import { RefundSummaryPanel } from "@/components/RefundSummaryPanel";
import { compareStore, useCompare, type CompareRef } from "@/state/compare";
import { checkoutIntentFingerprint, normalizePendingOrderStatus, pendingCheckoutStore, pendingVerificationState, usePendingCheckout, type PendingCheckoutItem } from "@/state/pendingCheckout";
import {
  parseDiscoveryIntent,
  removeDiscoveryCondition,
  restoreDiscoveryCondition,
  type DiscoveryCondition,
} from "@/lib/discovery";
import {
  Breadcrumbs,
  Container,
  EmptyState,
  Img,
  PriceTag,
  ProductCard,
  RatingStars,
  SectionTitle,
  Skeleton,
  Spinner,
} from "@/components/ui";
import { CartReviewPanel, useCartReview } from "@/components/cart-review";
import { checkoutGroup, checkoutPath } from "@/lib/cart-groups";
import { productShop } from "@/lib/product-seller";
import { CatalogControls, catalogParams, withoutCatalogFilters } from "@/components/catalog-controls";
import { offerSelection } from "@/lib/offer-selection";
import { variantForOptions, variantGallery } from "@/lib/variant-selection";
import { ProductOffers } from "@/components/offers";
import { CartDeliveryEstimate, DeliveryEstimate, DestinationPicker } from "@/components/shopping";
import { useShippingQuote } from "@/api/shipping-quote";
import { hasKnownShippingFee, hasServerQuoteId, hasServerQuoteSnapshot, isShippingQuoteReady, isShippingUnavailableError, shippingQuoteItems } from "@/lib/shipping-quote";
import { shoppingStore, useShopping, normalizeSavedSearch } from "@/state/shopping";
import { useAnalyticsConsent } from "@/state/analytics-consent";
import { StickyBar } from "@/components/experience";
import {
  ArrowRight, Bookmark, Eye, EyeOff, LockKeyhole, Mail, Package, ShieldCheck, UserRound, X,
  Store, ShoppingCart, ChevronDown, ImageOff,
  CheckCircle2,
  CircleCheckBig,
  Heart,
  Minus,
  Plus,
  Star,
  XCircle,
} from "lucide-react";

// These are the order states emitted by the order API. Only these states carry
// provider-confirmed payment evidence; creating an order or receiving a
// hosted checkout URL is deliberately not enough to show success.
const PAYMENT_CONFIRMED_STATUSES = new Set([
  "paid", "partially_shipped", "shipped", "delivered", "partially_refunded", "refunded",
]);
const REFUNDABLE_ORDER_STATUSES = new Set([
  "paid", "partially_shipped", "shipped", "delivered", "partially_refunded",
]);
const RETURNABLE_ORDER_STATUSES = new Set(["shipped", "delivered", "partially_refunded"]);
const EMPTY_CHECKOUT_FORM = { email: "", name: "", country: "", address: "", city: "", state: "", zip: "" };

function RetryableErrorState({ title, hint, onRetry }: { title: string; hint: string; onRetry: () => void }) {
  const { t } = useI18n();
  return (
    <div className="rounded-2xl border border-err/30 bg-err/10 p-6 text-center" data-status="error" role="alert" aria-live="assertive">
      <p className="font-sans text-lg font-semibold text-err">{title}</p>
      <p className="mt-2 text-sm text-ink-dim">{hint}</p>
      <button type="button" className="btn-outline mt-4 border-err/40 text-err hover:border-err hover:text-err" onClick={onRetry}>
        {t("common.retry")}
      </button>
    </div>
  );
}

function CatalogHeading({ title, total, description, action }: { title: string; total?: number; description?: string; action?: ReactNode }) {
  const { t, lang } = useI18n();
  return <div className="catalog-heading">
    <div>
      <h1>
        <bdi>{title}</bdi>
        <small role="status" aria-live="polite" aria-atomic="true" hidden={total === undefined}>
          <span className="sr-only">{t("search.resultsRegion")} </span>{total?.toLocaleString(lang)}
        </small>
      </h1>
      {description && <p>{description}</p>}
    </div>
    {action}
  </div>;
}

function MarketplaceControls({ data, category = false }: { data?: ProductListResult; category?: boolean }) {
  const facets = data?.facets as { brands?: string[]; attributes?: Array<{ key: string; label?: string; values?: string[] }> } | undefined;
  return <CatalogControls total={data?.total} category={category} currencies={data?.currencies || []}
    brands={facets?.brands} attributes={facets?.attributes} />;
}

function CompareLink() {
  const { t } = useI18n();
  const { items } = useCompare();
  return <Link to="/compare" className="btn-ghost shrink-0">{t("compare.title")}{items.length ? ` (${items.length})` : ""}</Link>;
}

function CompareButton({ product, shop }: { product: Product; shop?: string }) {
  const { t } = useI18n();
  const { items } = useCompare();
  const ref: CompareRef = { id: product.id, slug: product.slug, shop: productShop(product, shop) };
  const selected = items.some((item) => item.id === ref.id && (item.shop || "") === (ref.shop || ""));
  const [full, setFull] = useState(false);
  const toggle = () => {
    setFull(false);
    if (selected) {
      compareStore.remove(ref);
      return;
    }
    if (!compareStore.add(ref)) setFull(true);
  };
  return (
    <div className="mt-2 flex flex-wrap items-center gap-2">
      <button type="button" className={cn("btn-ghost px-3 py-1.5 text-xs", selected && "border-action-600 bg-action-50")} onClick={toggle} aria-pressed={selected}>
        {selected ? t("compare.remove") : t("compare.add")}
      </button>
      {full && <span className="text-xs text-err" role="status">{t("compare.limit")}</span>}
    </div>
  );
}

function ProductGridWithCompare({ items, shop }: { items: Product[]; shop?: string }) {
  return (
    <div className="marketplace-catalog-grid" data-product-count={items.length}>
      {items.map((product) => (
        <div key={`${product.seller?.tenant_id ?? "platform"}:${product.id}`} className="min-w-0">
          <ProductCard p={product} shop={shop} />
          <CompareButton product={product} shop={shop} />
        </div>
      ))}
    </div>
  );
}

export function ShopPage() {
  const { t } = useI18n();
  useSeo({
    title: t("nav.shop"),
    description:
      "Browse the MAP Shop catalog in 22 languages — supported destinations, tracked delivery, and import charges are confirmed at checkout.",
  });
  const [params] = useSearchParams();
  const { data, isLoading, isError, refetch } = useMarketplaceProducts(catalogParams(params));
  return (
    <Container className="marketplace-catalog-page catalog-listing">
      <Breadcrumbs items={[{ label: t("nav.shop") }]} />
      <CatalogHeading title={t("nav.shop")} total={data?.total} action={<CompareLink />} />
      <MarketplaceControls data={data} category={params.has("category")} />
      {isLoading ? (
        <div className="marketplace-catalog-grid">
          {Array.from({ length: 12 }).map((_, i) => <Skeleton key={i} className="marketplace-product-skeleton" />)}
        </div>
      ) : isError ? (
        <EmptyState title={t("common.loadError")} hint="">
          <button type="button" className="btn-outline mt-3" onClick={() => refetch()}>{t("common.retry")}</button>
        </EmptyState>
      ) : !data || data.items.length === 0 ? (
        <EmptyState title={t("common.empty")} hint={t("shop.empty")} />
      ) : (
        <ProductGridWithCompare items={data.items} />
      )}
    </Container>
  );
}

export function CategoryPage() {
  const { slug } = useParams();
  const [categoryParams] = useSearchParams();
  const { t } = useI18n();
  const { data: cats, isLoading: categoriesLoading, isError: categoriesError, refetch: retryCategories } = useCategories();
  const cat = cats?.find((c) => c.slug === slug || c.id === slug);
  const childCategories = (cats ?? []).filter((category) => category.parent_id === cat?.id);
  useSeo({
    title: cat?.name ?? t("nav.shop"),
    description:
      cat?.description ?? `Shop ${cat?.name ?? "products"} on MAP Shop — destination availability and import charges are disclosed at checkout.`,
    jsonLd: buildBreadcrumbLd([
      { label: t("nav.home"), to: "/" },
      { label: t("nav.shop"), to: "/shop" },
      { label: cat?.name ?? slug ?? "" },
    ]),
  });
  const { data, isLoading, isError, refetch } = useMarketplaceProducts(cat ? { ...catalogParams(categoryParams), category: cat.id } : undefined,
    !categoriesLoading && Boolean(cat));
  if (categoriesError) {
    return <Container className="py-16"><RetryableErrorState title={t("common.loadError")} hint={t("search.manualRecovery")} onRetry={() => retryCategories()} /></Container>;
  }
  if (!categoriesLoading && !cat) {
    return (
      <Container className="py-16">
        <Breadcrumbs items={[{ label: t("nav.shop"), to: "/shop" }, { label: slug ?? "" }]} />
        <EmptyState title={t("common.notFound")} hint={t("common.empty")}>
          <Link to="/shop" className="btn-primary mt-4">{t("nav.shop")}</Link>
        </EmptyState>
      </Container>
    );
  }
  return (
    <Container className="marketplace-catalog-page catalog-listing">
      <Breadcrumbs items={[{ label: t("nav.shop"), to: "/shop" }, { label: cat?.name ?? slug ?? "" }]} />
      <CatalogHeading title={cat?.name ?? t("nav.shop")} total={data?.total} description={cat?.description} action={<CompareLink />} />
      <MarketplaceControls data={data} />
      {childCategories.length > 0 && <div className="catalog-subcategories">{childCategories.map((category) => <Link key={category.id} to={`/c/${encodeURIComponent(category.slug || category.id)}`} className="chip bg-white hover:border-action-300 hover:text-action-700">{category.name}</Link>)}</div>}
      {categoriesLoading || isLoading ? (
        <div className="marketplace-catalog-grid">
          {Array.from({ length: 8 }).map((_, i) => <Skeleton key={i} className="marketplace-product-skeleton" />)}
        </div>
      ) : isError ? (
        <EmptyState title={t("common.loadError")} hint="">
          <button type="button" className="btn-outline mt-3" onClick={() => refetch()}>{t("common.retry")}</button>
        </EmptyState>
      ) : !data || data.items.length === 0 ? (
        <EmptyState title={t("common.empty")} hint={t("shop.empty")} />
      ) : (
        <ProductGridWithCompare items={data.items} />
      )}
    </Container>
  );
}

function ProductGallery({ images, name }: { images: string[]; name: string }) {
  const { t } = useI18n();
  const [selected, setSelected] = useState("");
  const [failed, setFailed] = useState<string[]>([]);
  const available = images.filter(url => !failed.includes(url));
  const current = available.includes(selected) ? selected : available[0];
  const discard = (url: string) => setFailed(previous => previous.includes(url) ? previous : [...previous, url]);

  return (
    <div className="marketplace-product-gallery">
      <div className="marketplace-product-image" data-pdp-image-stage>
        {current ? (
          <img key={current} src={current} alt={name} width={960} height={960} decoding="async"
            {...{ fetchpriority: "high" }} onError={() => discard(current)} />
        ) : (
          <div className="pdp-placeholder" role="img" aria-label={name} aria-describedby="pdp-image-message"
            data-image-placeholder="true" data-image-state={failed.length ? "error" : "missing"}>
            <ImageOff size={32} strokeWidth={1.5} aria-hidden="true" />
            <span id="pdp-image-message">{t(failed.length ? "product.imageError" : "product.imageUnavailable")}</span>
          </div>
        )}
      </div>
      {available.length > 1 && (
        <div className="marketplace-product-thumbnails">
          {available.map((url, i) => (
            <button type="button" key={url} aria-label={t("product.imageNumber", { name, n: i + 1 })}
              aria-current={url === current ? "true" : undefined} onClick={() => setSelected(url)}>
              <img src={url} alt="" width={56} height={56} onError={() => discard(url)} />
            </button>
          ))}
        </div>
      )}
    </div>
  );
}

export function ProductPage() {
  const { slug } = useParams();
  const [params, setParams] = useSearchParams();
  const shop = params.get("shop") || "";
  const contentSourceToken = params.get("content_source") || "";
  const { t, lang } = useI18n();
  const { data: p, isLoading, isError, error, refetch } = useProduct(slug, shop || undefined);
  const sellerShopQuery = useSellerShop(shop, lang);
  const reviewsQuery = useReviews(slug, shop || undefined);
  const reviewFeed = reviewsQuery.isSuccess ? reviewsQuery.data : undefined;
  const reviews = reviewFeed?.reviews;
  const { data: qa } = useProductQa(slug, shop || undefined);
  const askQuestion = useAskProductQuestion(slug, shop || undefined);
  const { add, notice } = useCart();
  const { openCart } = useUI();
  const navigate = useNavigate();
  const { has, toggle: toggleWish } = useWishlist();
  const { consent: analyticsConsent } = useAnalyticsConsent();
  const lastTrackedProductId = useRef("");
  const [qty, setQty] = useState(1);
  const [customization, setCustomization] = useState<Record<string, string>>({});
  useEffect(() => setCustomization({}), [p?.id]);
  const variants = p?.variants ?? [];
  const [selectedVariantId, setSelectedVariantId] = useState(params.get("variant") || "");
  const [selectedOptions, setSelectedOptions] = useState<Record<string, string> | null>(null);
  useEffect(() => { setSelectedVariantId(params.get("variant") || ""); setSelectedOptions(null); }, [p?.id, params.get("variant")]);
  const requested = offerSelection(variants, selectedVariantId);
  const selectedVariant = selectedOptions ? variantForOptions(variants, selectedOptions) : requested.variant;
  const requestedVariantUnavailable = !selectedOptions && requested.unavailable;
  const combinationUnavailable = Boolean(selectedOptions && !selectedVariant);
  const currentOptions = selectedOptions ?? selectedVariant?.options ?? {};
  const hasVariants = Boolean(p?.has_variants || variants.length);
  const availableStock = ["digital","subscription"].includes(p?.sale_policy?.kind || "") ? p?.purchase_limit || 99 : hasVariants ? selectedVariant?.stock : p?.stock;
  const selectedInStock = (hasVariants ? Boolean(selectedVariant?.in_stock) : Boolean(p?.in_stock))
    && !requestedVariantUnavailable && (availableStock == null || availableStock > 0);
  const maxQty = availableStock != null && availableStock > 0 ? Math.min(99, availableStock) : 99;
  const selectedPrice = selectedVariant?.price_cents ?? p?.price_cents ?? 0;
  const lowStock = selectedInStock && !["digital", "subscription"].includes(p?.sale_policy?.kind || "")
    && availableStock != null && availableStock <= 10;
  const purchaseActions = useRef<HTMLDivElement>(null);
  useEffect(() => {
    setQty((current) => Math.min(current, maxQty));
  }, [selectedVariant?.id, maxQty]);

  useEffect(() => { setQty(1); }, [p?.id]);
  useEffect(() => { if (p?.id) shoppingStore.view({ id: p.id, shop: shop || undefined }); }, [p?.id, shop]);

  useSeo({
    title: p?.name,
    description: p?.description,
    image: p?.image_url,
    type: "product",
    jsonLd: p
      ? [
          buildProductLd(p, pageUrl(`/product/${p.slug ?? p.id}${shop ? `?shop=${encodeURIComponent(shop)}` : ""}`)),
          buildBreadcrumbLd([
            { label: t("nav.home"), to: "/" },
            { label: t("nav.shop"), to: "/shop" },
            { label: p.name },
          ]),
        ]
      : undefined,
  });

  const imgs = combinationUnavailable || requestedVariantUnavailable ? [] : variantGallery(p, selectedVariant);
  const rating = reviewFeed?.summary?.average ?? 0;
  const ratingCount = reviewFeed?.summary?.count ?? 0;
  const seller = p?.seller?.store_slug && p.seller.store_name ? p.seller : sellerShopQuery.data;

  // 必须声明在下面的早退之前——hooks 不能条件调用。依赖 p?.id 而非 p，
  // 避免 react-query 后台重取返回新对象引用时重复上报同一次浏览。
  useEffect(() => {
    if (!shouldTrackCurrentProductView(analyticsConsent, p?.id, lastTrackedProductId.current)) return;
    lastTrackedProductId.current = p!.id;
    trackFunnel("product_view", { product_id: p!.id, contentSourceToken });
  }, [analyticsConsent, p?.id, contentSourceToken]);

  if (isLoading) {
    return (
      <Container className="py-6">
        <p className="sr-only" role="status">{t("common.loading")}</p>
        <Skeleton className="mb-6 h-4 w-48" />
        <div className="grid gap-10 lg:grid-cols-2">
          <Skeleton className="aspect-[4/5] w-full rounded-2xl" />
          <div className="flex flex-col gap-4">
            <Skeleton className="h-9 w-2/3" />
            <Skeleton className="h-5 w-1/3" />
            <Skeleton className="h-7 w-1/4" />
            <Skeleton className="h-24 w-full" />
            <Skeleton className="h-12 w-full rounded-xl" />
          </div>
        </div>
      </Container>
    );
  }
  if (isError) {
    const notFound = error instanceof ShopApiError && error.status === 404;
    return (
      <Container className="py-16">
        {notFound ? (
          <EmptyState title={t("common.notFound")} hint={t("product.notFoundHint")}>
            <Link to="/shop" className="btn-primary mt-4">{t("nav.shop")}</Link>
          </EmptyState>
        ) : (
          <RetryableErrorState title={t("common.loadError")} hint={t("product.loadErrorHint")} onRetry={() => refetch()} />
        )}
      </Container>
    );
  }
  if (!p) {
    return (
      <Container className="py-16">
        <EmptyState title={t("common.notFound")} hint={t("product.notFoundHint")}>
          <Link to="/shop" className="btn-primary mt-4">{t("nav.shop")}</Link>
        </EmptyState>
      </Container>
    );
  }

  const unavailable = requestedVariantUnavailable || combinationUnavailable ? t("offers.unavailable") : t("common.outOfStock");
  const purchase = (checkout = false) => {
    if (!selectedInStock) return;
    if (!add(p, qty, selectedVariant, shop, customization, contentSourceToken, seller?.store_name)) {
      purchaseActions.current?.scrollIntoView({ block: "center" });
      return;
    }
    if (checkout) navigate(checkoutPath(productShop(p, shop), p.currency));
    else openCart();
  };

  return (
    <Container className="marketplace-product-page">
      <Breadcrumbs items={[{ label: t("nav.shop"), to: "/shop" }, { label: p.name }]} />
      <div className="marketplace-product-layout">
        <ProductGallery key={JSON.stringify([p.id, shop, selectedVariant?.id])} images={imgs} name={p.name} />
        <div className="marketplace-product-panel">
          <h1 data-pdp-title className="marketplace-product-title" dir="auto">{p.name}</h1>
          {seller?.store_slug && seller.store_name && (
            <Link
              to={`/shop/${encodeURIComponent(seller.store_slug)}`}
              data-seller-link={seller.store_slug}
              data-pdp-seller
              className="pdp-seller"
            >
              <Store size={17} aria-hidden="true" />
              <bdi>{seller.store_name}</bdi>
            </Link>
          )}
          {rating > 0 && ratingCount > 0 && (
            <a href="#pdp-reviews" className="pdp-rating" data-review-summary="published" data-review-count={ratingCount}>
              <RatingStars value={rating} />
              <span className="text-ink-faint">({ratingCount} {t("product.reviews")})</span>
            </a>
          )}
          <div className="marketplace-product-price-summary" data-pdp-price-summary>
            {combinationUnavailable ? <p className="text-sm text-err" role="alert">{t("product.combinationUnavailable")}</p> : <PriceTag cents={selectedPrice} compare={p.compare_at_price_cents} currency={p.currency} from={!selectedVariant && p.price_from} taxMode={p.display_mode} taxRateBps={p.tax_rate_bps} taxCollected={p.tax_collected} size="lg" />}
            <span className="text-xs text-ink-dim" data-currency-role="catalog">{t("market.currency")}: {p.currency}</span>
            <span className="pdp-stock" data-in-stock={selectedInStock} role="status">
              {selectedInStock
                ? <CheckCircle2 size={16} aria-hidden="true" />
                : <XCircle size={16} aria-hidden="true" />}
              {selectedInStock ? (lowStock ? t("product.lowStock", { n: availableStock }) : t("product.cardAvailable")) : unavailable}
            </span>
          </div>
          {requestedVariantUnavailable && <p className="text-sm text-err" role="alert">{t("offers.variantUnavailable")} <button type="button" className="underline" onClick={() => { const next = new URLSearchParams(params); next.delete("variant"); setSelectedVariantId(""); setSelectedOptions(null); setParams(next, {replace:true}); }}>{t("offers.resetVariant")}</button></p>}
          {(!p.sale_policy?.kind || p.sale_policy.kind === "physical") && !requestedVariantUnavailable && !combinationUnavailable && (
            <div className="marketplace-product-delivery-summary" data-pdp-delivery-summary>
              <DeliveryEstimate productId={p.id} variantId={selectedVariant?.id} quantity={qty} shop={shop || undefined} inStock={selectedInStock} currency={p.currency} />
            </div>
          )}

          {hasVariants && (
            <div className="mt-4 space-y-3" aria-label={t("product.options")}>
              <p className="text-sm font-medium text-ink">{t("product.specs")}</p>
              {(p.option_names?.length ? p.option_names : Array.from(new Set(variants.flatMap((variant) => Object.keys(variant.options ?? {}))))).map((name, dimensionIndex) => {
                const values = Array.from(new Set(variants.map((variant) => variant.options?.[name]).filter(Boolean))) as string[];
                return <div key={name}>
                  <p className="mb-1.5 text-xs text-ink-faint">{variantText(name, t)}</p>
                  <div className="flex flex-wrap gap-2">
                    {values.map((value) => {
                      const selected = currentOptions[name] === value;
                      const match = variantForOptions(variants, { ...currentOptions, [name]: value });
                      const unavailable = !match || !match.in_stock;
                      const thumbnail = dimensionIndex === 0 ? variants.find(v => v.options?.[name] === value && v.image_url)?.image_url : undefined;
                      return <button type="button" key={value}
                        onClick={() => setSelectedOptions({ ...currentOptions, [name]: value })}
                        aria-pressed={selected}
                        title={!match ? t("product.combinationUnavailable") : !match.in_stock ? t("common.outOfStock") : variantText(value, t)}
                        className={cn("pdp-option-button inline-flex min-h-11 items-center gap-2 rounded-lg border px-3 py-2 text-sm transition-colors", unavailable && "border-dashed", selected ? "border-action-600 bg-action-600 text-white" : "border-line text-ink hover:border-action-300")}>
                        {thumbnail && <img key={thumbnail} src={thumbnail} alt="" className="h-9 w-9 rounded object-contain bg-white" onError={event => event.currentTarget.hidden = true} />}
                        <span className={unavailable ? "line-through decoration-current/40" : ""}>{variantText(value, t)}</span>
                        {unavailable && <span className="sr-only">{!match ? t("product.combinationUnavailable") : t("common.outOfStock")}</span>}
                      </button>;
                    })}
                  </div>
                </div>;
              })}
              {selectedVariant && <p className="text-xs text-ink-faint">SKU: {selectedVariant.sku || selectedVariant.id}</p>}
            </div>
          )}

          {p.sale_policy?.kind && p.sale_policy.kind !== 'physical' && <div className="mt-5 space-y-3 rounded-xl border border-line p-4">
            <p className="font-medium">{t(`sale.${p.sale_policy.kind}`)}</p>
            {p.sale_policy.production_days ? <p>{t('sale.productionDays', {days:p.sale_policy.production_days})}</p> : null}
            {p.sale_policy.dispatch_by && <p>{t('sale.dispatchBy', {date:new Date(p.sale_policy.dispatch_by).toLocaleDateString()})}</p>}
            {p.sale_policy.kind === 'subscription' && <p>{t('sale.recurring', {count:p.sale_policy.interval_count || 1, interval:t(`sale.${p.sale_policy.interval || 'month'}`)})}</p>}
            {(p.sale_policy.custom_fields || []).map(field => <label key={field.key} className="block text-sm">{field.label}{field.required ? ' *' : ''}
              {field.kind === 'choice' ? <select className="mt-1 w-full rounded-lg border border-line p-2" value={customization[field.key] || ''} onChange={e=>setCustomization({...customization,[field.key]:e.target.value})}><option value="">—</option>{field.choices.map(c=><option key={c}>{c}</option>)}</select>
              : <input className="mt-1 w-full rounded-lg border border-line p-2" maxLength={field.max_length} value={customization[field.key] || ''} onChange={e=>setCustomization({...customization,[field.key]:e.target.value})}/>}
            </label>)}
          </div>}

          {notice && <p role="alert" className="mt-3 text-sm text-err">{notice}</p>}
          <div className="pdp-adjustments">
            <div className="flex items-center rounded-full border border-line" role="group" aria-label={t("cart.qty")}>
              <button type="button" aria-label={t("product.qtyDec")} disabled={qty <= 1} onClick={() => setQty((q) => Math.max(1, q - 1))} className="pdp-quantity-stepper flex items-center justify-center text-ink-dim transition-colors hover:text-action-700 disabled:cursor-not-allowed disabled:opacity-40">
                <Minus className="h-4 w-4" aria-hidden="true" />
              </button>
              <span className="w-8 text-center text-sm font-medium" aria-live="polite">{qty}</span>
              <button type="button" aria-label={t("product.qtyInc")} disabled={qty >= maxQty} onClick={() => setQty((q) => Math.min(maxQty, q + 1))} className="pdp-quantity-stepper flex items-center justify-center text-ink-dim transition-colors hover:text-action-700 disabled:cursor-not-allowed disabled:opacity-40">
                <Plus className="h-4 w-4" aria-hidden="true" />
              </button>
            </div>
            <CompareButton product={p} shop={shop} />
            <button
              type="button"
              aria-label={has(p.id) ? t("product.wishRemove") : t("product.wishSave")}
              aria-pressed={has(p.id)}
              onClick={() => toggleWish(p.id)}
              className={cn("flex h-11 w-11 shrink-0 items-center justify-center rounded-full border transition-colors", has(p.id) ? "border-action-200 bg-action-50 text-action-600" : "border-line text-ink-dim hover:text-action-700")}
            >
              <Heart className={cn("h-5 w-5", has(p.id) && "fill-current")} aria-hidden="true" />
            </button>
          </div>
          <div ref={purchaseActions} className="pdp-actions mt-6" data-pdp-actions>
            <button type="button" className="btn-primary" disabled={!selectedInStock} onClick={() => purchase()} data-action="add-to-cart">
              <ShoppingCart size={18} aria-hidden="true" />
              {selectedInStock ? t("product.addToCart") : unavailable}
            </button>
            <button type="button" className="btn-outline" disabled={!selectedInStock} onClick={() => purchase(true)} data-action="buy-now">
              {t("product.buyNow")}
            </button>
          </div>
          <div className="pdp-help">
            <SupportLink productId={p.id} />
            <Link to="/policy/returns" className="link-action">{t("policy.returns")}</Link>
          </div>
          {!requestedVariantUnavailable && (!hasVariants || selectedVariant) && <div className="marketplace-product-offer-summary" data-pdp-offer-summary><ProductOffers key={`${p.id}:${selectedVariant?.id || ""}`} productId={p.id} shop={shop} variantId={selectedVariant?.id} /></div>}

          <div className="pdp-details">
            {p.description && <Accordion title={t("product.details")} defaultOpen>
              <p className="mb-1 text-xs text-ink-faint">{t("product.merchantInfo")}</p>
              <p className="whitespace-pre-line">{p.description}</p>
            </Accordion>}
            <Accordion title={t("product.shipping")}>
              <p className="mb-2 text-xs text-ink-faint">{t("product.storePolicy")}</p>
              <ul className="flex flex-col gap-2">
                {!["digital", "subscription"].includes(p.sale_policy?.kind || "") && <li><Link to="/policy/shipping" className="link-action">{t("policy.shipping")}</Link></li>}
                <li><Link to="/policy/returns" className="link-action">{t("policy.returns")}</Link></li>
                <li className="flex items-start gap-2"><CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-success" aria-hidden="true" /> {t("product.supportLangs")}</li>
              </ul>
            </Accordion>
            {selectedVariant?.sku && <Accordion title={t("product.specs")}>
              <p>{t("product.specsLine", { sku: selectedVariant.sku, currency: p.currency })}</p>
            </Accordion>}
            {p.model?.attributes?.length ? (
              <Accordion title={t("product.specs")}>
                <dl className="grid grid-cols-2 gap-2 text-sm">
                  {p.model.attributes.map((attribute) => (
                    <div key={attribute.attribute_def_id}>
                      <dt className="text-ink-faint">{attribute.key}</dt>
                      <dd className="text-ink-dim">{String(attribute.value ?? "")}</dd>
                    </div>
                  ))}
                </dl>
              </Accordion>
            ) : null}
            {p.model?.bundle_items?.length ? (
              <Accordion title={t("product.details")}>
                <ul className="space-y-1 text-sm text-ink-dim">
                  {p.model.bundle_items.map((item) => (
                    <li key={item.child_id}>{item.child_id} × {item.qty}</li>
                  ))}
                </ul>
              </Accordion>
            ) : null}
            {p.model?.relations?.length ? (
              <Accordion title={t("product.related")}>
                <div className="flex flex-wrap gap-2">
                  {p.model.relations.map((relation) => (
                    <Link key={`${relation.kind}-${relation.to_id}`} to={`/product/${relation.to_id}${shop ? `?shop=${encodeURIComponent(shop)}` : ""}`}
                      className="chip text-xs">
                      {relation.kind}: {relation.to_id}
                    </Link>
                  ))}
                </div>
              </Accordion>
            ) : null}
          </div>
        </div>
      </div>

      <div className="mt-14 grid gap-12 lg:grid-cols-[1fr_1.4fr]">
        <section>
          <h2 id="pdp-reviews" className="font-sans text-2xl text-ink">{t("product.reviews")}</h2>
          {reviewsQuery.isLoading ? (
            <div className="mt-4 space-y-3" aria-busy="true">
              <span className="sr-only" role="status">{t("common.loading")}</span>
              <Skeleton className="h-24 w-full" />
            </div>
          ) : reviewsQuery.isError ? (
            <div className="mt-4 rounded-xl border border-err/30 bg-err/10 p-4 text-sm text-err" role="alert" data-review-state="error">
              <p>{t("product.reviewsLoadError")}</p>
              <button type="button" className="btn-outline mt-3 border-err/40 px-3 py-1.5 text-xs text-err hover:border-err hover:text-err" onClick={() => reviewsQuery.refetch()}>{t("common.retry")}</button>
            </div>
          ) : !reviews || reviews.length === 0 ? (
            <p className="mt-3 text-sm text-ink-dim" data-review-state="empty">{t("reviews.empty")}</p>
          ) : (
            <ul className="mt-4 flex flex-col gap-4">
              {reviews.map((r) => (
                <li key={r.id} className="card-surface p-4">
                  <div className="flex items-center justify-between">
                    <span className="font-medium text-ink">{r.author ?? "Anonymous"}</span>
                    <RatingStars value={r.rating} />
                  </div>
                  {r.title && <p className="mt-1 font-medium">{r.title}</p>}
                  {r.body && <p className="mt-1 text-sm text-ink-dim">{r.body}</p>}
                  {r.photos && r.photos.length > 0 && (
                    <div className="mt-3 flex gap-2">
                      {r.photos.map((ph, i) => (
                        <Img key={i} src={ph} alt="" className="h-16 w-16 rounded-lg" />
                      ))}
                    </div>
                  )}
                  {r.reply && (
                    <p className="mt-3 rounded-lg bg-action-50 p-3 text-sm text-ink-dim">
                      <span className="font-medium text-action-700">MAP Shop</span> · {r.reply}
                    </p>
                  )}
                </li>
              ))}
            </ul>
          )}
          <WriteReview productId={p.id} />
          <AskQuestion productId={p.id} shop={shop} mutation={askQuestion} />
        </section>
        <RelatedProducts category={p.category} exclude={p.id} shop={shop} />
      </div>
      {qa?.questions?.length ? (
        <section className="mt-14">
          <h2 className="font-sans text-2xl text-ink">{t("faq.title")}</h2>
          <div className="mt-4 space-y-3">
            {qa.questions.map((question) => (
              <article key={question.id} className="card-surface p-4">
                <p className="font-medium text-ink">Q: {question.question}</p>
                {question.answers.map((answer) => (
                  <p key={answer.id} className="mt-2 text-sm text-ink-dim">
                    A: {answer.body}
                  </p>
                ))}
              </article>
            ))}
          </div>
        </section>
      ) : null}
      {!requestedVariantUnavailable && (!hasVariants || selectedVariant) && (
        <StickyBar p={p} variant={selectedVariant} anchor={purchaseActions} quantity={qty} inStock={selectedInStock} onAdd={() => purchase()} />
      )}
    </Container>
  );
}

function AskQuestion({ productId, shop, mutation }: {
  productId: string;
  shop: string;
  mutation: ReturnType<typeof useAskProductQuestion>;
}) {
  const { isLoggedIn } = useSession();
  const [question, setQuestion] = useState("");
  if (!isLoggedIn) return null;
  return (
    <form className="mt-6 card-surface p-4" onSubmit={(event) => {
      event.preventDefault();
      const value = question.trim();
      if (!value) return;
      mutation.mutate({ product_id: productId, question: value, shop: shop || undefined });
      setQuestion("");
    }}>
      <p className="font-medium text-ink">我要提问</p>
      <div className="mt-3 flex gap-2">
        <input className="input min-w-0 flex-1" value={question}
          onChange={(event) => setQuestion(event.target.value)}
          placeholder="问问尺寸、材质或配送问题" maxLength={1000} />
        <button className="btn-primary" disabled={mutation.isPending || !question.trim()}>
          {mutation.isPending ? "提交中…" : "提问"}
        </button>
      </div>
      {mutation.isSuccess && <p className="mt-2 text-xs text-success">问题已提交审核。</p>}
      {mutation.isError && <p className="mt-2 text-xs text-err">{(mutation.error as Error).message}</p>}
    </form>
  );
}

/**
 * 写评价：只对「本人已妥投且尚未评价」的订单行开放。
 *
 * 这条规则由后端强校验（防刷评），前端据此决定是否展示表单——直接给所有人
 * 一个输入框、提交时再报 404，比不展示更让人困惑。
 */
function WriteReview({ productId }: { productId: string }) {
  const { t } = useI18n();
  const { isLoggedIn } = useSession();
  const { data: reviewable } = useReviewableItems();
  const create = useCreateReview(productId);
  const [rating, setRating] = useState(5);
  const [title, setTitle] = useState("");
  const [body, setBody] = useState("");
  const [photoUrls, setPhotoUrls] = useState("");

  if (!isLoggedIn) return null;
  const item = (reviewable ?? []).find((i: any) => i.product_id === productId);
  if (!item) return null;   // 没买过 / 已评过：不展示入口

  if (create.isSuccess) {
    return (
      <p className="mt-6 flex items-start gap-2 rounded-xl bg-success/10 p-4 text-sm text-success" role="status">
        <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0" aria-hidden="true" />
        {t("product.reviewPendingReview")}
      </p>
    );
  }
  return (
    <form
      className="mt-6 flex flex-col gap-3 card-surface p-4"
      onSubmit={(e) => {
        e.preventDefault();
        create.mutate({
          order_item_id: item.order_item_id, rating, title, body,
          photos: photoUrls.split(",").map((url) => url.trim()).filter(Boolean),
        });
      }}
    >
      <p className="font-medium text-ink">{t("product.writeReview")}</p>
      <div className="flex items-center gap-2" role="group" aria-label={t("reviews.yourRating")}>
        {[1, 2, 3, 4, 5].map((n) => (
          <button
            key={n}
            type="button"
            aria-pressed={n === rating}
            aria-label={t("product.starRating", { n })}
            onClick={() => setRating(n)}
            className={cn("flex h-11 w-11 items-center justify-center rounded-full", n <= rating ? "text-action-600" : "text-ink-faint")}
          >
            <Star className={cn("h-6 w-6", n <= rating && "fill-current")} aria-hidden="true" />
          </button>
        ))}
      </div>
      <input className="input" maxLength={128} placeholder={t("product.reviewTitle")} value={title} onChange={(e) => setTitle(e.target.value)} />
      <textarea className="input min-h-24" maxLength={2000} placeholder={t("product.reviewBody")} value={body} onChange={(e) => setBody(e.target.value)} />
      <input className="input" maxLength={2048} placeholder="图片链接，英文逗号分隔" value={photoUrls} onChange={(e) => setPhotoUrls(e.target.value)} />
      <button className="btn-primary" disabled={create.isPending}>{t("product.submitReview")}</button>
      {create.isError && <p className="text-sm text-err">{(create.error as Error).message}</p>}
    </form>
  );
}

function Accordion({ title, children, defaultOpen = false }: { title: string; children: ReactNode; defaultOpen?: boolean }) {
  const [open, setOpen] = useState(defaultOpen);
  return (
    <div className="border-b border-line">
      <button
        type="button"
        onClick={() => setOpen((o) => !o)}
        aria-expanded={open}
        className="flex w-full items-center justify-between py-3 text-left text-sm font-medium text-ink"
      >
        {title}
        <Plus className={cn("h-4 w-4 shrink-0 text-action-500 transition-transform", open && "rotate-45")} aria-hidden="true" />
      </button>
      {open && <div className="pb-4 text-sm leading-relaxed text-ink-dim">{children}</div>}
    </div>
  );
}

function RelatedProducts({ category, exclude, shop }: { category?: string; exclude?: string; shop?: string }) {
  const { t } = useI18n();
  const { data } = useProducts(category ? { category, limit: 5, shop } : { limit: 5, shop });
  const items = (data?.items ?? []).filter((p) => p.id !== exclude).slice(0, 4);
  if (items.length === 0) return null;
  return (
    <section>
      <h2 className="font-sans text-2xl text-ink">{t("product.related")}</h2>
      <div className="mt-4 grid grid-cols-2 gap-4">
        {items.map((p) => <ProductCard key={p.id} p={p} shop={shop} />)}
      </div>
    </section>
  );
}

function compareUnknown(t: (key: string) => string) {
  return <span className="text-ink-faint">{t("compare.unknown")}</span>;
}

export function ComparePage() {
  const { t, lang } = useI18n();
  useSeo({ title: t("compare.title"), noindex: true });
  const { items } = useCompare();
  const queries = useQueries({
    queries: items.map((item) => ({
      queryKey: ["compare-product", item.id, item.slug, item.shop, lang],
      queryFn: () => shopApi.getProduct(item.slug || item.id, item.shop || undefined),
      retry: false,
    })),
  });
  const products = queries.map((query) => query.data as Product | undefined);
  const loading = queries.some((query) => query.isLoading);
  const remove = (item: CompareRef) => compareStore.remove(item);
  const rows: Array<{ label: string; value: (product?: Product) => ReactNode }> = [
    { label: t("compare.price"), value: (product) => product ? money(product.price_cents, product.currency) : compareUnknown(t) },
    {
      label: t("compare.tax"),
      value: (product) => {
        if (!product) return compareUnknown(t);
        if (product.display_mode === "gross" && product.tax_rate_bps != null) return t("price.taxIncluded", { pct: (product.tax_rate_bps / 100).toFixed(product.tax_rate_bps % 100 === 0 ? 0 : 2) });
        if (product.display_mode === "gross") return t("compare.taxIncludedUnknownRate");
        if (product.tax_collected === false) return t("price.taxOnDelivery");
        if (product.tax_collected === true) return t("price.taxCollected");
        if (product.display_mode === "net") return t("price.taxExcluded");
        return compareUnknown(t);
      },
    },
    {
      label: t("compare.availability"),
      value: (product) => {
        if (!product || product.in_stock == null) return compareUnknown(t);
        return product.stock == null ? (product.in_stock ? t("product.inStock") : t("common.outOfStock")) : `${product.in_stock ? t("product.inStock") : t("common.outOfStock")} · ${product.stock}`;
      },
    },
    {
      label: t("compare.delivery"),
      value: () => compareUnknown(t),
    },
    {
      label: t("compare.specifications"),
      value: (product) => {
        const names = product?.option_names?.filter(Boolean) ?? [];
        return names.length ? names.join(", ") : compareUnknown(t);
      },
    },
    {
      label: t("compare.merchantDescription"),
      value: (product) => product?.description || compareUnknown(t),
    },
  ];
  const attributes = new Map<string, string>();
  products.forEach(product => product?.model?.attributes?.forEach(attribute => {
    attributes.set(attribute.attribute_def_id || attribute.key, attribute.key);
  }));
  attributes.forEach((label, id) => rows.push({ label, value: product => {
    const attribute = product?.model?.attributes?.find(value => (value.attribute_def_id || value.key) === id);
    if (attribute?.value == null) return compareUnknown(t);
    return typeof attribute.value === "object" ? JSON.stringify(attribute.value) : String(attribute.value);
  } }));
  if (!items.length) {
    return <Container className="py-8"><SectionTitle title={t("compare.title")} /><EmptyState title={t("compare.empty")}><Link to="/shop" className="btn-primary mt-4">{t("nav.shop")}</Link></EmptyState></Container>;
  }
  return (
    <Container className="py-8">
      <div className="flex flex-wrap items-end justify-between gap-4">
        <SectionTitle title={t("compare.title")} sub={t("compare.sub" )} />
        <button type="button" className="btn-ghost mb-8" onClick={() => compareStore.clear()}>{t("compare.clear")}</button>
      </div>
      {loading ? <div className="grid grid-cols-1 gap-4 sm:grid-cols-3"><Skeleton className="h-56" /><Skeleton className="h-56" /><Skeleton className="h-56" /></div> : (
        <div className="overflow-x-auto rounded-2xl border border-line bg-white shadow-card">
          <table className="min-w-[680px] w-full border-collapse text-left text-sm">
            <thead>
              <tr className="border-b border-line bg-action-50/60">
                <th scope="col" className="w-40 p-4 font-medium text-ink-dim">{t("compare.facts")}</th>
                {items.map((item, index) => {
                  const product = products[index];
                  return <th scope="col" key={`${item.shop}:${item.id}`} className="min-w-48 p-4 align-top"><div className="flex items-start justify-between gap-2"><Link to={`/product/${product?.slug || item.slug || item.id}${item.shop ? `?shop=${encodeURIComponent(item.shop)}` : ""}`} className="font-sans text-lg font-semibold text-ink hover:text-action-700">{product?.name || item.id}</Link><button type="button" className="text-xs text-ink-faint hover:text-err" onClick={() => remove(item)} aria-label={t("compare.removeProduct", { value: product?.name || item.id })}>×</button></div>{queries[index].isError && <p className="mt-2 text-xs text-err">{t("compare.unavailable")}</p>}</th>;
                })}
              </tr>
            </thead>
            <tbody>
              {rows.map((row) => {
                const rendered = products.map((product) => row.value(product));
                const textValues = rendered.map((value) => typeof value === "string" ? value : "").filter(Boolean);
                const differs = new Set(textValues).size > 1;
                return <tr key={row.label} className="border-b border-line last:border-0"><th scope="row" className="p-4 align-top font-medium text-ink-dim">{row.label}</th>{rendered.map((value, index) => <td key={`${row.label}-${index}`} className={cn("p-4 align-top text-ink", differs && "bg-amber-50/50")}>{value}{differs && <span className="mt-1 block text-[10px] font-medium uppercase tracking-wide text-amber-700">{t("compare.differs")}</span>}</td>)}</tr>;
              })}
            </tbody>
          </table>
        </div>
      )}
      <p className="mt-4 text-xs leading-5 text-ink-faint">{t("compare.disclosure")}</p>
    </Container>
  );
}

export function CartPage() {
  const { t } = useI18n();
  useSeo({ title: t("cart.title"), noindex: true });
  const { items, groups } = useCart();
  const cartReview = useCartReview(items);
  const navigate = useNavigate();
  return (
    <Container className="cart-page">
      <div className="cart-page-header">
        <h1>{t("cart.title")}</h1>
        {items.length > 0 && <DestinationPicker />}
      </div>
      {items.length === 0 ? (
        <EmptyState title={t("cart.empty")} hint="">
          <Link to="/shop" className="btn-primary mt-4">{t("nav.shop")}</Link>
        </EmptyState>
      ) : (
        <>
          {groups.length > 1 && <p className="text-sm text-ink-dim">{t("cart.groupHint")}</p>}
          <CartReviewPanel review={cartReview} />
          {groups.map(group => <section key={group.key} className="cart-group">
            <div className="min-w-0">
              <CartGroupHeading group={group} />
              <CartLines group={group} />
            </div>
            <div className="cart-group-summary">
              <div className="cart-subtotal">
                <span>{t("cart.subtotal")}</span>
                <strong>{money(group.subtotalCents, group.currency)} {group.currency}</strong>
              </div>
              <CartDeliveryEstimate items={group.items} shop={group.shop || undefined} currency={group.currency} />
              <button type="button" className="btn-primary mt-4 w-full" data-action="checkout-group"
                onClick={() => navigate(checkoutPath(group.shop, group.currency))}>
                {t(groups.length === 1 ? "cart.checkout" : "cart.checkoutGroup")}<ArrowRight size={18} aria-hidden="true" className="rtl:rotate-180" />
              </button>
            </div>
          </section>)}
          <Link to="/shop" className="cart-review-link">{t("nav.shop")}</Link>
        </>
      )}
    </Container>
  );
}

export function CheckoutPage() {
  const { t, lang } = useI18n();
  useSeo({ title: t("checkout.title"), noindex: true });
  const { consent: analyticsConsent } = useAnalyticsConsent();
  const { items: allItems, groups, consume } = useCart();
  const [checkoutParams] = useSearchParams();
  const selectedGroup = checkoutGroup(groups, checkoutParams.get("group"));
  const sellerName = useCartSeller(selectedGroup);
  const items = selectedGroup?.items ?? [];
  const itemCount = items.reduce((count, item) => count + item.qty, 0);
  const subtotalCents = selectedGroup?.subtotalCents ?? 0;
  const currency = selectedGroup?.currency ?? "";
  const shop = selectedGroup?.shop ?? "";
  const cartReview = useCartReview(items);
  const cartReviewReady = cartReview.isSuccess && !cartReview.isFetching && cartReview.data.every(row => !row.issue);
  const checkoutRevision = JSON.stringify([selectedGroup?.key, items.map(i => [i.id, i.qty, i.price_cents, i.customization])]);
  const currentRevision = useRef(checkoutRevision);
  currentRevision.current = checkoutRevision;
  const handledOrder = useRef("");
  const beginCheckoutAction = useRef({ identity: "__uninitialized__", sent: false });
  const { isLoggedIn } = useSession();
  const pending = usePendingCheckout();
  const [done, setDone] = useState(false);
  const [order, setOrder] = useState<CheckoutResult | null>(null);
  const [submitError, setSubmitError] = useState("");
  const [idempotencyConflict, setIdempotencyConflict] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  const attemptKey = useRef("");
  const initializedFingerprint = useRef("");
  const [form, setForm] = useState(() => ({ ...EMPTY_CHECKOUT_FORM, country: shoppingStore.getSnapshot().country }));
  const { country: destinationCountry } = useShopping();
  const set = (k: keyof typeof form) => (e: any) => setForm((f) => ({ ...f, [k]: e.target.value }));
  const setCountry = (e: React.ChangeEvent<HTMLSelectElement>) => {
    const nextCountry = e.target.value.trim().toUpperCase();
    shoppingStore.setCountry(nextCountry);
    setForm((current) => ({ ...current, country: nextCountry, state: "", zip: "" }));
  };
  useEffect(() => {
    setForm((current) => ({ ...current, country: destinationCountry, state: "", zip: "" }));
  }, [destinationCountry]);
  const quoteLines = items.map((item) => ({ productId: item.productId, variantId: item.variant_id, quantity: item.qty }));
  const quoteItems = shippingQuoteItems(quoteLines);
  const country = form.country.trim().toUpperCase();
  const addressCopy = country === "US"
    ? { region: t("checkout.state"), postal: t("checkout.zipCode"), postalMode: "numeric" as const }
    : country === "CA"
      ? { region: t("checkout.province"), postal: t("checkout.postalCode"), postalMode: "text" as const }
      : { region: t("checkout.stateProvince"), postal: t("checkout.postalCode"), postalMode: country === "DE" ? "numeric" as const : "text" as const };
  const paymentCurrency = currency.trim().toUpperCase();
  const zones = useQuery({
    queryKey: ["checkout-shipping-zones"],
    queryFn: shopApi.getShippingZones,
    retry: false,
  });
  const allDigital = items.length > 0 && items.every(i => ["digital","subscription"].includes(i.sale_policy?.kind || ""));
  const checkoutMarkets = STOREFRONT_MARKETS;
  const quote = useShippingQuote({
    country,
    shop: shop || undefined,
    lines: quoteLines,
    revision: `${currency}:${subtotalCents}`,
    currency,
    enabled: items.length > 0,
  });
  const quoteReady = hasServerQuoteId(quote.data?.quote_id)
    && hasServerQuoteSnapshot(quote.data?.quote_snapshot, quote.data?.quote_id)
    && quote.data?.subtotal_cents === subtotalCents
    && hasKnownShippingFee(quote.data.total_cents)
    && quote.data.fee_quote_complete !== false
    && quote.data.tax?.status === "confirmed"
    && hasKnownShippingFee(quote.data.tax.tax_cents)
    && hasKnownShippingFee(quote.data.tax.duty_cents)
    && quote.data.brokerage?.status === "confirmed"
    && quote.data.brokerage.currency === currency
    && hasKnownShippingFee(quote.data.brokerage.amount_cents)
    && isShippingQuoteReady(quote.isCurrent, quote.data?.currency, currency, quote.data?.shipping_fee_cents, quote.data?.tax, quote.data?.charges);
  const quoteDisplay = quote.isCurrent && quote.data?.currency === currency && hasKnownShippingFee(quote.data.shipping_fee_cents) ? quote.data : undefined;
  const paymentMethods = useQuery({
    // The Order service owns payment routing. Do not infer a payment option
    // from a language, shipping zone, or a previously selected provider.
    queryKey: ["checkout-payment-methods", country, paymentCurrency, shop, quoteItems],
    queryFn: () => shopApi.getPaymentMethods(
      country, paymentCurrency, shop || undefined, quoteItems),
    enabled: country.length === 2 && paymentCurrency.length === 3 && items.length > 0,
    retry: false,
  });
  const paymentMethodsComplete = country.length === 2
    && paymentCurrency.length === 3
    && paymentMethods.isSuccess
    && !paymentMethods.isFetching;
  const availablePaymentMethods = (paymentMethods.data?.methods ?? []).filter(
    (method) => typeof method.code === "string" && method.code.trim().length > 0,
  );
  const hasAvailablePaymentMethod = paymentMethodsComplete
    && availablePaymentMethods.length > 0;
  const checkoutActionIdentity = `${selectedGroup?.key ?? ""}|${checkoutParams.get("group") ?? ""}`;
  if (beginCheckoutAction.current.identity !== checkoutActionIdentity) {
    beginCheckoutAction.current = {
      identity: checkoutActionIdentity,
      sent: false,
    };
  }
  const checkoutProductIds = Array.from(new Set(items.map((item) => item.productId))).slice(0, 50);
  const checkoutItems = items.map((item) => ({
    product_id: item.productId,
    ...(item.variant_id ? { variant_id: item.variant_id } : {}),
    ...(item.content_source_token ? { content_source_token: item.content_source_token } : {}),
  })).slice(0, 50);

  const cartIntentItems: PendingCheckoutItem[] = items.map((item) => ({
    product_id: item.productId,
    ...(item.cart_revision ? { cart_revision: item.cart_revision } : {}),
    ...(item.variant_id ? { variant_id: item.variant_id } : {}),
    qty: item.qty,
    currency: item.currency,
    ...(item.shop ? { shop: item.shop } : {}),
  }));
  const cartFingerprint = checkoutIntentFingerprint(cartIntentItems);
  const checkoutFingerprint = `${cartFingerprint}|${country}`;
  const pendingMatches = Boolean(pending.idempotency_key
    && pending.destination_country === country
    && checkoutIntentFingerprint(pending.items) === cartFingerprint);
  // A pending order remains verifiable even if another cart group is selected
  // or quantities change while the buyer is at the payment provider.
  const pendingForCart = pendingMatches ? pending : null;

  // Restore the persisted idempotency key only for the exact same cart. A
  // changed basket cannot reuse its key and must explicitly resolve the old attempt.
  useEffect(() => {
    if (initializedFingerprint.current === checkoutFingerprint) return;
    initializedFingerprint.current = checkoutFingerprint;
    if (pendingMatches) {
      attemptKey.current = pending.idempotency_key;
    } else {
      attemptKey.current = "";
    }
  }, [checkoutFingerprint, pending.idempotency_key, pendingMatches]);

  // On return from a hosted provider, verify the order through the real
  // member/guest endpoint. There is no frontend inference from checkout_url.
  const pendingOrderNo = pendingForCart?.order_no || "";
  const guestAccess = pendingOrderNo
    ? guestOrderStore.get().find((row) => row.order_no === pendingOrderNo)
    : undefined;
  const memberOrders = useQuery({
    queryKey: ["pending-checkout-order", pendingOrderNo],
    queryFn: shopApi.getOrders,
    enabled: Boolean(isLoggedIn && pendingOrderNo),
    retry: false,
  });
  const guestOrder = useQuery({
    queryKey: ["pending-checkout-guest", pendingOrderNo, guestAccess?.token],
    queryFn: () => shopApi.lookupGuestOrder(pendingOrderNo, guestAccess?.token || ""),
    enabled: Boolean(!isLoggedIn && pendingOrderNo && guestAccess?.token),
    retry: false,
  });
  const verifiedOrder: OrderSummary | undefined = isLoggedIn
    ? memberOrders.data?.orders.find((candidate) => candidate.order_no === pendingOrderNo)
    : guestOrder.data;
  const verifiedOrderStatus = normalizePendingOrderStatus(verifiedOrder);
  const paymentConfirmed = Boolean(verifiedOrder && PAYMENT_CONFIRMED_STATUSES.has(verifiedOrderStatus));
  const pendingStatusQuery = isLoggedIn ? memberOrders : guestOrder;
  const [verificationTimedOut, setVerificationTimedOut] = useState(false);
  const verificationState = pendingVerificationState({
    hasOrder: Boolean(verifiedOrder),
    isLoading: pendingStatusQuery.isLoading,
    isFetching: pendingStatusQuery.isFetching,
    isError: pendingStatusQuery.isError,
    confirmed: paymentConfirmed,
    timedOut: verificationTimedOut,
  });

  useEffect(() => {
    if (!pendingOrderNo || paymentConfirmed || !pendingStatusQuery.isFetching) {
      if (!pendingStatusQuery.isFetching) setVerificationTimedOut(false);
      return;
    }
    setVerificationTimedOut(false);
    const timeout = window.setTimeout(() => setVerificationTimedOut(true), 5000);
    return () => window.clearTimeout(timeout);
  }, [paymentConfirmed, pendingOrderNo, pendingStatusQuery.isFetching]);

  useEffect(() => {
    if (!pendingOrderNo || !verifiedOrder || handledOrder.current === pendingOrderNo) return;
    if (verifiedOrderStatus === "cancelled") {
      // The failed order cannot be replayed safely. Keep the cart and allow a
      // fresh idempotency key on the next submit.
      pendingCheckoutStore.clear();
      attemptKey.current = "";
      return;
    }
    if (!paymentConfirmed) return;
    handledOrder.current = pendingOrderNo;
    setOrder({
      id: verifiedOrder.id,
      order_id: verifiedOrder.id,
      order_no: verifiedOrder.order_no,
      total_cents: verifiedOrder.total_cents,
      checkout_url: "",
    });
    consume(pending.items);
    pendingCheckoutStore.clear();
    setDone(true);
  }, [consume, pending.items, paymentConfirmed, pendingOrderNo, verifiedOrder?.id, verifiedOrderStatus]);

  // A checkout navigation is one buyer action. Wait for the current selected
  // group to pass its real cart review and for cookie-backed consent; do not
  // replay a former route or emit again on consent/rerender updates.
  useEffect(() => {
    if (beginCheckoutAction.current.sent
      || analyticsConsent !== "granted"
      || !cartReviewReady
      || checkoutProductIds.length === 0) return;
    beginCheckoutAction.current.sent = true;
    trackFunnel("begin_checkout", {
      product_ids: checkoutProductIds,
      checkoutItems,
    });
  }, [analyticsConsent, cartReviewReady, checkoutActionIdentity, checkoutRevision]);

  if (done) {
    return (
      <div data-status="payment-confirmed" data-payment-confirmation="confirmed">
        <Container className="py-20 text-center">
          <div className="mx-auto mb-4 flex h-16 w-16 items-center justify-center rounded-full bg-action-50 text-action-700">
            <CircleCheckBig className="h-8 w-8" aria-hidden="true" />
          </div>
          <h1 className="font-sans text-3xl text-ink">{t("checkout.success")}</h1>
          <p className="mt-2 text-ink-dim">#{order?.order_no}</p>
          <div className="mt-6 flex justify-center gap-3">
            <Link to="/orders" className="btn-outline">{t("account.orders")}</Link>
            {allItems.length > 0 && <Link to="/cart" className="btn-outline">{t("cart.reviewGroups")}</Link>}
            <Link to="/shop" className="btn-primary">{t("nav.shop")}</Link>
          </div>
        </Container>
      </div>
    );
  }

  const startFreshCheckout = () => {
    // A fresh attempt keeps the cart but intentionally drops the old order's
    // idempotency key. The address/email remain component-local and are also
    // cleared so the buyer explicitly enters a new checkout payload.
    if (submitting) return;
    pendingCheckoutStore.clear();
    attemptKey.current = "";
    setForm({ ...EMPTY_CHECKOUT_FORM, country: destinationCountry });
    setSubmitError("");
    setIdempotencyConflict(false);
  };

  const validForm = Boolean(form.email.trim() && form.name.trim() && country.length === 2 && (allDigital || (form.city.trim() && form.address.trim())));
  const submit = async (e: React.FormEvent<HTMLFormElement>) => {
    e.preventDefault();
    if (!validForm || !e.currentTarget.checkValidity() || !zones.isSuccess) return;
    if (submitting || !quoteReady || !hasServerQuoteId(quote.data?.quote_id) || !selectedGroup || items.length > 50) return;
    if (!cartReviewReady) { setSubmitError(t("cart.reviewBlocked")); return; }
    // Keep this guard in the submit path as well as on the disabled button:
    // pressing Enter, a stale DOM event, or a future UI change must never
    // create an order before Order has returned a method for this exact
    // country/currency pair.
    if (!hasAvailablePaymentMethod) {
      setSubmitError(paymentMethods.isError
        ? t("checkout.paymentMethodsError")
        : paymentMethodsComplete
          ? t("checkout.paymentMethodsUnavailable")
          : t("checkout.paymentMethodsChecking"));
      return;
    }
    if (pendingOrderNo) {
      setSubmitError(t("checkout.pendingStartNew"));
      return;
    }
    if (pending.idempotency_key && !pendingMatches) {
      setSubmitError(t("cart.pendingUnknown"));
      return;
    }
    setSubmitError("");
    setIdempotencyConflict(false);
    setSubmitting(true);
    const payload = {
      guest_email: form.email,
      session_id: analyticsSessionId(),
      address: {
        name: form.name, country, line1: form.address,
        city: form.city, state: form.state, zip: form.zip, phone: "", line2: "",
      },
      items: items.map((i) => ({ product_id: i.productId, variant_id: i.variant_id, qty: i.qty, customization: i.customization })),
      currency,
      shop: shop || undefined,
      quote_id: quote.data.quote_id,
      quote_snapshot: quote.data.quote_snapshot,
    };
    const meta = { item_count: items.length, subtotal_cents: subtotalCents, currency };
    try {
      const freshReview = await cartReview.refetch();
      if (!freshReview.isSuccess || freshReview.data.some(row => row.issue) || currentRevision.current !== checkoutRevision) {
        setSubmitError(t("cart.reviewBlocked"));
        return;
      }
      if (!attemptKey.current) {
        attemptKey.current = crypto.randomUUID?.() || `checkout-${Date.now()}-${Math.random().toString(36).slice(2)}`;
      }
      // Persist references before leaving this origin. This envelope contains
      // no address, email, prices, tax, or stock facts and survives provider
      // navigation even if the create response is interrupted afterwards.
      const pendingItems: PendingCheckoutItem[] = items.map((item) => ({
        product_id: item.productId,
    ...(item.cart_revision ? { cart_revision: item.cart_revision } : {}),
        ...(item.variant_id ? { variant_id: item.variant_id } : {}),
        qty: item.qty,
        currency: item.currency,
        ...(item.shop ? { shop: item.shop } : {}),
      }));
      pendingCheckoutStore.save({
        version: 2,
        idempotency_key: attemptKey.current,
        destination_country: country,
        items: pendingItems,
      });
      const created = await shopApi.createOrder(payload, attemptKey.current);
      if (created.guest_token) guestOrderStore.save(created.order_no, created.guest_token);
      setOrder(created);
      pendingCheckoutStore.update(created.order_no);
      if (created?.checkout_url) {
        trackFunnel("payment_redirect", {
          order_id: created.id,
          analyticsRedirectToken: created.analytics_redirect_token,
          analyticsRedirectIdempotencyKey: created.analytics_redirect_idempotency_key,
        });
        // Do not clear the cart before payment confirmation. Returning from a
        // hosted checkout will re-fetch order status and clear only on a
        // provider-confirmed paid state.
        window.location.assign(created.checkout_url);
        return;
      }
      // Some deployments create an order without a resume URL. Keep both the
      // cart and pending envelope, and let the status query prove what happened.
      setSubmitError(t("checkout.pendingConfirmation"));
    } catch (err) {
      trackFunnel("payment_fail", { meta });
      if ((err as { status?: number }).status === 409) {
        setIdempotencyConflict(true);
        setSubmitError(t("checkout.idempotencyConflict"));
      } else {
        setSubmitError((err as Error).message || t("checkout.submitError"));
      }
    } finally {
      setSubmitting(false);
    }
  };

  const canSubmit = validForm && zones.isSuccess && quoteReady
    && hasAvailablePaymentMethod && cartReviewReady && !submitting && items.length <= 50 && !pendingOrderNo
    && (!pending.idempotency_key || pendingMatches);
  const pendingBanner = pendingOrderNo && !paymentConfirmed ? (
    <div
      className="mb-5 rounded-xl border border-amber-300 bg-amber-50 p-4 text-sm text-amber-950"
      role={verificationState === "unknown" || verificationState === "no_access" ? "alert" : "status"}
      aria-live={verificationState === "unknown" || verificationState === "no_access" ? "assertive" : "polite"}
      data-status={verificationState === "unknown" ? "payment-unknown" : verificationState === "no_access" ? "payment-no-access" : verificationState === "checking" ? "payment-checking" : "payment-pending"}
      data-payment-confirmation="unconfirmed"
    >
      <p className="font-medium">{verificationState === "checking"
        ? t("checkout.pendingChecking")
        : verificationState === "unknown"
          ? t("checkout.pendingVerificationError")
          : verificationState === "no_access"
            ? t("checkout.pendingNoAccess")
            : verifiedOrder
              ? t("checkout.pendingPayment", { status: verifiedOrderStatus })
              : t("checkout.pendingNoAccess")}</p>
      <p className="mt-1">{t("checkout.pendingOrder", { value: pendingOrderNo })}</p>
      {verifiedOrder && !verifiedOrder.checkout_url && <p className="mt-1">{t("checkout.pendingNoResume")}</p>}
      <div className="mt-3 flex flex-wrap items-center gap-3">
        {verifiedOrder?.checkout_url && <a href={verifiedOrder.checkout_url} className="btn-outline border-amber-500 px-3 py-1.5 text-xs text-amber-950 hover:border-amber-700">{t("checkout.continuePayment")}</a>}
        {(isLoggedIn || guestAccess) && <button type="button" className="btn-outline border-amber-500 px-3 py-1.5 text-xs text-amber-950 hover:border-amber-700" data-action="retry-payment-verification" onClick={() => { setVerificationTimedOut(false); void pendingStatusQuery.refetch(); }}>{t("common.retry")}</button>}
        <button type="button" className="btn-outline border-amber-500 px-3 py-1.5 text-xs text-amber-950 hover:border-amber-700" onClick={startFreshCheckout}>{t("checkout.startNew")}</button>
      </div>
    </div>
  ) : null;
  const conflictBanner = idempotencyConflict && !pendingOrderNo ? (
    <div className="mb-5 rounded-xl border border-err/30 bg-err/10 p-4 text-sm text-err" role="alert" aria-live="assertive" data-status="error">
      <p className="font-medium">{t("checkout.idempotencyConflict")}</p>
      <button type="button" className="btn-outline mt-3 border-err/40 px-3 py-1.5 text-xs text-err hover:border-err" onClick={startFreshCheckout}>{t("checkout.startNew")}</button>
    </div>
  ) : null;

  const totalReady = quoteReady && cartReviewReady;
  const quoteIncomplete = quote.isCurrent && quoteDisplay && !quoteReady;
  const submitHint = pendingOrderNo || submitError || submitting ? ""
    : !cartReviewReady && !cartReview.isFetching ? t("cart.reviewBlocked")
    : !validForm && zones.isSuccess && (!country || (quoteReady && hasAvailablePaymentMethod)) ? t("checkout.completeFields")
    : "";

  return (
    <Container className="checkout-page">
      <h1>{t("checkout.title")}</h1>
      {pendingOrderNo && <p className="my-3 text-sm" role="status">{t("cart.pendingChanged")}</p>}
      {pending.idempotency_key && !pendingOrderNo && !pendingMatches && <div className="my-4" role="alert">
        <p>{t("cart.pendingUnknown")}</p>
        <button type="button" className="btn-outline mt-2" onClick={startFreshCheckout}>{t("checkout.startNew")}</button>
      </div>}
      {items.length > 50 && <p className="my-4 text-err" role="alert">{t("cart.tooManyLines")}</p>}
      {pendingBanner}
      {conflictBanner}
      {items.length === 0 ? (
        <EmptyState title={t(allItems.length ? "cart.selectGroup" : "cart.empty")}>
          <Link to={allItems.length ? "/cart" : "/shop"} className="btn-primary mt-4">{t(allItems.length ? "cart.reviewGroups" : "nav.shop")}</Link>
        </EmptyState>
      ) : (
        <form className="checkout-layout" onSubmit={submit}>
          <div className="checkout-basket">
            <details className="checkout-card" data-checkout-summary key={selectedGroup?.key}>
              <summary>
                <Store size={21} aria-hidden="true" />
                <span data-currency-role="payment">
                  <strong><bdi>{sellerName}</bdi></strong>
                  <span>{t("cart.itemCount", { count: itemCount })} · <bdi>{currency}</bdi></span>
                </span>
                <span className="checkout-subtotal">
                  <span>{t("cart.subtotal")}</span>
                  <strong><bdi>{money(subtotalCents, currency)}</bdi></strong>
                </span>
                <ChevronDown size={18} aria-hidden="true" />
              </summary>
              <ul>
                {items.map(item => (
                  <li key={item.id}>
                    <span className="checkout-image" aria-hidden="true">
                      {item.image_url
                        ? <Img src={item.image_url} alt="" fallback="card" className="h-full w-full" />
                        : <Package size={22} />}
                    </span>
                    <span>
                      <bdi>{item.name}</bdi>
                      {item.variant_label && <span className="block text-ink-dim">{variantText(item.variant_label, t)}</span>}
                      <span className="block text-ink-dim"><bdi>{money(item.price_cents, item.currency)}</bdi> × {item.qty}</span>
                    </span>
                    <strong><bdi>{money(item.price_cents * item.qty, item.currency)}</bdi></strong>
                  </li>
                ))}
              </ul>
            </details>
            {!pendingOrderNo && <CartReviewPanel review={cartReview} />}
          </div>

          <fieldset className="checkout-card checkout-fields" disabled={submitting} aria-labelledby="checkout-details">
            <h2 id="checkout-details"><UserRound size={20} aria-hidden="true" />{t("checkout.contactAndDelivery")}</h2>
            <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
              <label className="checkout-field">
                <span>{t("account.email")} <span aria-hidden="true">*</span></span>
                <input className="input" required type="email" name="email" autoComplete="email" dir="auto" value={form.email} onChange={set("email")} />
              </label>
              <label className="checkout-field">
                <span>{t("checkout.name")} <span aria-hidden="true">*</span></span>
                <input className="input" required name="name" autoComplete="name" dir="auto" value={form.name} onChange={set("name")} />
              </label>
            </div>
            <div className={allDigital ? undefined : "grid grid-cols-1 gap-4 sm:grid-cols-2"}>
              <label className="checkout-field">
                <span>{t("checkout.country")} <span aria-hidden="true">*</span></span>
                <select className="input" required name="country" autoComplete="country" value={form.country} onChange={setCountry} disabled={zones.isLoading || zones.isError}>
                  <option value="">{zones.isLoading ? `${t("common.loading")}…` : t("market.destination")}</option>
                  {checkoutMarkets.map((market) => <option key={market.code} value={market.code}>{market.name} ({market.code})</option>)}
                </select>
              </label>
              {!allDigital && (
                <label className="checkout-field">
                  <span>{t("checkout.city")} <span aria-hidden="true">*</span></span>
                  <input className="input" required name="city" autoComplete="address-level2" dir="auto" value={form.city} onChange={set("city")} />
                </label>
              )}
            </div>
            {zones.isError && (
              <div className="rounded-xl border border-err/30 bg-err/10 p-4 text-sm text-err" role="alert">
                <p>{t("checkout.zonesError")}</p>
                <button type="button" className="btn-outline mt-3 border-err/40 text-sm text-err" onClick={() => zones.refetch()}>{t("common.retry")}</button>
              </div>
            )}
            {!allDigital && (
              <>
                <label className="checkout-field">
                  <span>{t("checkout.address")} <span aria-hidden="true">*</span></span>
                  <input className="input" required name="address" autoComplete="address-line1" dir="auto" value={form.address} onChange={set("address")} />
                </label>
                <div className="grid grid-cols-1 gap-4 sm:grid-cols-2" data-address-country={country}>
                  <label className="checkout-field">
                    <span>{addressCopy.region}</span>
                    <input className="input" name="region" autoComplete="address-level1" dir="auto" data-address-field="region" value={form.state} onChange={set("state")} />
                  </label>
                  <label className="checkout-field">
                    <span>{addressCopy.postal}</span>
                    <input className="input" name="postal" autoComplete="postal-code" dir="auto" inputMode={addressCopy.postalMode} data-address-field="postal" value={form.zip} onChange={set("zip")} />
                  </label>
                </div>
              </>
            )}
          </fieldset>

          <section className="checkout-card checkout-cost" aria-labelledby="checkout-fees">
            <h2 id="checkout-fees">{t("fees.details")}<bdi>{currency}</bdi></h2>
            <div className="checkout-charge"><span>{t("cart.subtotal")}</span><bdi>{money(subtotalCents, currency)}</bdi></div>
            {quoteDisplay ? (
              <div data-status="quote-current" data-quote-state={quoteReady ? "ready" : "not_quoted"}>
                <div className="checkout-charge">
                  <span>{t("order.shipping")}{!allDigital && quoteDisplay.zone && <> · <bdi>{quoteDisplay.zone}</bdi></>}</span>
                  <bdi>{money(quoteDisplay.shipping_fee_cents, quoteDisplay.currency)}</bdi>
                </div>
                {!allDigital && quoteDisplay.service_level && (
                  <p className="checkout-note"><bdi>{quoteDisplay.service_level === "tracked_standard" ? t("checkout.trackedStandard") : quoteDisplay.service_level}</bdi></p>
                )}
                {!allDigital && quoteReady && quoteDisplay.eta_min_business_days > 0 && quoteDisplay.eta_max_business_days >= quoteDisplay.eta_min_business_days && (
                  <p className="checkout-note">{t("market.eta", { min: quoteDisplay.eta_min_business_days, max: quoteDisplay.eta_max_business_days })}</p>
                )}
                <div className="checkout-charge">
                  <span>{t(quoteDisplay.tax?.tax_included_in_price ? "checkout.taxIncluded" : "order.tax")}</span>
                  <bdi>{quoteDisplay.tax?.status === "confirmed" && hasKnownShippingFee(quoteDisplay.tax.tax_cents) ? money(quoteDisplay.tax.tax_cents, currency) : t("offers.notQuoted")}</bdi>
                </div>
                <div className="checkout-charge">
                  <span>{t("fees.duty")}</span>
                  <bdi>{quoteDisplay.tax?.status === "confirmed" && hasKnownShippingFee(quoteDisplay.tax.duty_cents) ? money(quoteDisplay.tax.duty_cents, currency) : t("offers.notQuoted")}</bdi>
                </div>
                {quoteDisplay.tax?.status === "confirmed" && quoteDisplay.tax.collected === false && hasKnownShippingFee(quoteDisplay.tax.due_on_delivery_cents) && (
                  <p className="checkout-note">{t("checkout.estimatedDueOnDelivery", { amount: money(quoteDisplay.tax.due_on_delivery_cents, currency) })}</p>
                )}
                {quoteDisplay.brokerage?.status === "confirmed" && hasKnownShippingFee(quoteDisplay.brokerage.amount_cents)
                  ? <div className="checkout-charge" data-charge-kind="brokerage" data-charge-status={quoteDisplay.brokerage.status} data-charge-source={quoteDisplay.brokerage.source} data-charge-currency={quoteDisplay.brokerage.currency}>
                      <span>{t("fees.brokerage")}</span><bdi>{money(quoteDisplay.brokerage.amount_cents, quoteDisplay.brokerage.currency)}</bdi>
                    </div>
                  : <div className="checkout-charge" data-status="fee-quote-incomplete" data-charge-kind="brokerage" data-charge-status={quoteDisplay.brokerage?.status || "unknown"} data-charge-source={quoteDisplay.brokerage?.source || "none"} data-charge-currency={quoteDisplay.brokerage?.currency || quoteDisplay.currency}>
                      <span>{t("fees.brokerage")}</span><span>{t("offers.notQuoted")}</span>
                    </div>}
              </div>
            ) : (
              <div className="checkout-charge">
                <span>{t("order.shipping")} · {t("order.tax")} · {t("fees.duty")} · {t("fees.brokerage")}</span>
                <span>{t("offers.notQuoted")}</span>
              </div>
            )}
            {!quote.isCurrent && !quote.isError && country.length === 2 && (
              <p className="mt-3 text-sm text-ink-dim" role="status" aria-live="polite" data-status="quote-refreshing">{t("checkout.quoteLoading")}</p>
            )}
            {(quote.isError || (quote.isCurrent && !quoteReady)) && country.length === 2 && (
              <div className="mt-3 rounded-xl border border-err/30 bg-err/10 p-3 text-sm text-err" role="alert" data-status={isShippingUnavailableError(quote.error) ? "destination-unavailable" : "quote-unavailable"} data-quote-reason={isShippingUnavailableError(quote.error) ? "shipping-unavailable" : undefined}>
                <p>{isShippingUnavailableError(quote.error) ? t("market.destinationUnavailable") : quoteIncomplete ? t("checkout.refreshFees") : t("checkout.quoteError")}</p>
                <button type="button" className="btn-outline mt-2 border-err/40 text-sm text-err" onClick={() => quote.refetch()}>{t("common.retry")}</button>
              </div>
            )}
            <div className="checkout-charge" data-checkout-total data-total-state={totalReady ? "ready" : "pending"} aria-live="polite">
              <span>{t("checkout.amountDue")}</span>
              {totalReady && quoteDisplay
                ? <strong><bdi>{money(quoteDisplay.total_cents, quoteDisplay.currency)}</bdi></strong>
                : <span>{t("offers.priceUnavailable")}</span>}
            </div>
            {country.length !== 2 ? (
              <p className="checkout-note" role="status" aria-live="polite">
                {t("checkout.paymentMethodsSelectCountry")}
              </p>
            ) : paymentMethods.isFetching || paymentMethods.isPending ? (
              <p className="mt-3 text-sm text-ink-dim" role="status" aria-live="polite" data-status="payment-methods-checking">
                {t("checkout.paymentMethodsChecking")}
              </p>
            ) : hasAvailablePaymentMethod ? (
              <div className="mt-4 border-t border-line pt-4">
                <h3 className="text-sm font-semibold text-ink">{t("checkout.paymentMethodsTitle")}</h3>
                <div className="mt-2 flex flex-wrap gap-2">
                  {availablePaymentMethods.map((method) => (
                    <span key={method.code} className="chip text-xs">{method.display_name || method.code}</span>
                  ))}
                </div>
                <p className="checkout-note">{t("checkout.paymentMethodsHint")} {t("checkout.paymentMethodsVerifiedBy")}</p>
              </div>
            ) : paymentMethods.isError ? (
              <div className="mt-3 rounded-xl border border-amber-300 bg-amber-50 p-3 text-xs text-amber-900" role="alert">
                <p>{t("checkout.paymentMethodsError")}</p>
                <button type="button" className="btn-outline mt-2 border-amber-400 px-3 py-1.5 text-xs text-amber-900 hover:border-amber-600 hover:text-amber-900" onClick={() => paymentMethods.refetch()}>{t("common.retry")}</button>
              </div>
            ) : (
              <div className="mt-3 rounded-xl border border-amber-300 bg-amber-50 p-3 text-xs text-amber-900" role="alert" data-status="payment-methods-unavailable">
                <p>{t("checkout.paymentMethodsUnavailable")}</p>
                <p className="mt-1 text-amber-800">{t("checkout.paymentMethodsVerifiedBy")}</p>
                <button type="button" className="btn-outline mt-2 border-amber-400 px-3 py-1.5 text-xs text-amber-900 hover:border-amber-600 hover:text-amber-900" onClick={() => paymentMethods.refetch()}>{t("common.retry")}</button>
              </div>
            )}
            {submitError && <p className="mt-3 text-sm text-err" role="alert">{submitError}</p>}
            <button className="btn-primary mt-4 w-full" type="submit" disabled={!canSubmit} aria-describedby={submitHint ? "checkout-next-step" : undefined}>
              {submitting ? t("checkout.submitting") : t("checkout.placeOrder")}
            </button>
            {submitHint && <p id="checkout-next-step" className="checkout-note text-center">{submitHint}</p>}
          </section>
        </form>
      )}
    </Container>
  );
}

function searchEvidence(product: Product, query: string, lang: string, t: (key: string, vars?: Record<string, any>) => string) {
  const terms = query.toLocaleLowerCase().split(/\s+/).map((term) => term.replace(/[^\p{L}\p{N}-]/gu, "")).filter((term) => term.length > 1);
  const name = product.name || "";
  const description = product.description || "";
  const nameHit = terms.some((term) => name.toLocaleLowerCase().includes(term));
  const descriptionHit = !nameHit && terms.some((term) => description.toLocaleLowerCase().includes(term));
  const tagHit = !nameHit && !descriptionHit && (product.tags ?? []).find((tag) => terms.some((term) => tag.toLocaleLowerCase().includes(term)));
  const reason = nameHit
    ? t("search.reasonName", { value: name })
    : descriptionHit
      ? t("search.reasonDescription", { value: name })
      : tagHit
        ? t("search.reasonTag", { value: tagHit })
        : t("search.reasonCatalog", { value: name });
  const date = product.created_at ? new Date(product.created_at) : null;
  const listedOn = date && !Number.isNaN(date.valueOf())
    ? t("search.listedOn", { value: new Intl.DateTimeFormat(lang, { dateStyle: "medium" }).format(date) })
    : "";
  return { reason, listedOn };
}

function SearchResultGrid({ items, query, lang, t, region = "results", showEvidence = true }: { items: Product[]; query: string; lang: string; t: (key: string, vars?: Record<string, any>) => string; region?: "results" | "recommendations"; showEvidence?: boolean }) {
  const sparse = items.length > 0 && items.length <= 2;
  return (
    <div className={sparse ? "search-result-grid search-result-grid--sparse" : "search-result-grid marketplace-catalog-grid"} data-search-region={region} data-search-density={sparse ? "sparse" : "full"} data-search-count={items.length} data-product-count={items.length}>
      {items.map((product) => {
        const evidence = searchEvidence(product, query, lang, t);
        return (
          <div key={`${product.seller?.tenant_id ?? "platform"}:${product.id}`} className="min-w-0">
            <ProductCard p={product} searchQuery={query} />
            {showEvidence && <div className="px-1 pt-2 text-[11px] leading-4 text-ink-faint" role="note">
              <p>{evidence.reason}</p>
              {evidence.listedOn && <p>{evidence.listedOn}</p>}
            </div>}
          </div>
        );
      })}
    </div>
  );
}

function conditionText(condition: DiscoveryCondition, t: (key: string, vars?: Record<string, any>) => string) {
  if (condition.kind === "budget") return t("search.conditionBudget", { value: condition.value });
  if (condition.kind === "audience") return t("search.conditionAudience", { value: condition.value });
  return t("search.conditionOccasion", { value: condition.value });
}

/** Search has an actionable error state, not the shared empty-state treatment. */
function SearchErrorState({ title, hint, onRetry, retryLabel }: { title: string; hint: string; onRetry: () => void; retryLabel: string }) {
  return (
    <div className="rounded-2xl border border-err/30 bg-err/10 p-6 text-center" data-status="error" role="alert" aria-live="assertive">
      <p className="font-sans text-lg font-semibold text-err">{title}</p>
      <p className="mt-2 text-sm text-ink-dim">{hint}</p>
      <button type="button" className="btn-outline mt-4 border-err/40 text-err hover:border-err hover:text-err" onClick={onRetry}>{retryLabel}</button>
    </div>
  );
}

export function SearchPage() {
  const { t, lang } = useI18n();
  useSeo({ title: t("nav.search"), noindex: true });
  const [params, setParams] = useSearchParams();
  const q = catalogParams(params).q || "";
  const [history, setHistory] = useState<{ query: string; conditions: DiscoveryCondition[] }>({ query: q, conditions: [] });
  // A new query from the global search box must not inherit a previous undo.
  const undoStack = history.query === q ? history.conditions : [];
  const { searches: localSearches, country } = useShopping();
  const { isLoggedIn } = useSession();
  const serverSearches = useSavedSearches();
  const savedActions = useSavedSearchMutations();
  const [saveError, setSaveError] = useState("");
  const savedParams = new URLSearchParams(params); savedParams.delete("page");
  const savedQuery = normalizeSavedSearch(savedParams.toString(), country);
  const searches = isLoggedIn ? serverSearches.searches : localSearches;
  const saved = searches.some(item => item.search === savedQuery);
  const hasSearchFilters = ["category", "brand", "attribute_key", "attribute_value", "in_stock", "min_rating", "min_price_cents", "max_price_cents"].some((key) => params.has(key));
  const intent = parseDiscoveryIntent(q);
  const { data, isLoading, isError, refetch } = useMarketplaceProducts(catalogParams(params));
  const noExactMatch = !!q && !isLoading && !isError && !!data && data.total === 0;
  const { data: fallback, isLoading: fallbackLoading } = useMarketplaceProducts(
    { page: 1, sort: "rating", limit: 8, currency: params.get("currency") || "USD" },
    noExactMatch && !(data?.suggestions?.length),
  );
  useEffect(() => {
    // 等列表回来再报，才能带上 results_count。未知用后端默认 -1；
    // 0 是「零命中」，必须等 total 到了才能写。
    if (!q || isLoading || !data) return;
    trackShopEvent("search", {
      query: q,
      results_count: data.total,
      intent_conditions: intent.conditions.map((condition) => ({ kind: condition.kind, value: condition.value })),
      catalog_fallback: data.fallback === true,
    });
  }, [q, isLoading, data]);
  const editQuery = (query: string, conditions: DiscoveryCondition[] = []) => {
    setHistory({ query, conditions });
    const updated = new URLSearchParams(params);
    if (query) updated.set("q", query); else updated.delete("q");
    updated.delete("page");
    setParams(updated);
  };
  const remove = (condition: DiscoveryCondition) => {
    editQuery(removeDiscoveryCondition(q, condition), [...undoStack, condition]);
  };
  const undo = () => {
    const condition = undoStack.at(-1);
    if (condition) editQuery(restoreDiscoveryCondition(q, condition), undoStack.slice(0, -1));
  };
  const clearSearchFilters = () => setParams(withoutCatalogFilters(params));
  const toggleSavedSearch = async () => {
    setSaveError("");
    try {
      if (isLoggedIn) {
        const current = searches.find(item => item.search === savedQuery);
        if (current?.id) await savedActions.remove.mutateAsync(current.id);
        else await savedActions.save.mutateAsync({ query: q, search: savedQuery });
      } else if (saved) shoppingStore.removeSearch(savedQuery);
      else shoppingStore.saveSearch({ query: q, search: savedQuery });
    } catch {
      setSaveError(lang.startsWith("zh") ? "无法确认账号保存状态，搜索未改变。" : "Could not update the account saved search; nothing changed.");
    }
  };
  const saveLabel = t(saved ? "market.removeSearch" : "market.saveSearch");
  const serverSuggestions = data?.suggestions ?? [];
  const recommendationItems = serverSuggestions.length ? serverSuggestions : (fallback?.items ?? []);
  return (
    <Container className="catalog-listing">
      <Breadcrumbs items={[{ label: t("nav.search") }]} />
      <CatalogHeading title={q ? `“${q}”` : t("search.resultsRegion")} total={data?.total} action={q && (
        <button type="button" className="catalog-save btn-ghost" aria-label={saveLabel} title={saveLabel}
          aria-pressed={saved} onClick={toggleSavedSearch} disabled={savedActions.save.isPending || savedActions.remove.isPending}>
          <Bookmark size={18} fill={saved ? "currentColor" : "none"} aria-hidden="true" />
          <span>{saveLabel}</span>
        </button>
      )} />
      {saveError && <p className="text-sm text-err" role="alert">{saveError}</p>}
      <MarketplaceControls data={data} category={params.has("category")} />
      {(intent.conditions.length > 0 || undoStack.length > 0) && (
        <section className="catalog-intent" aria-label={t("search.intentTitle")}>
          {intent.conditions.map(condition => (
            <button key={condition.id} type="button" className="catalog-chip" onClick={() => remove(condition)}
              aria-label={t("search.removeCondition", { value: condition.value })}>
              {conditionText(condition, t)}<X size={14} aria-hidden="true" />
            </button>
          ))}
          {undoStack.length > 0 && <button type="button" className="catalog-clear" onClick={undo}>{t("search.undo")}</button>}
          <details>
            <summary>{t("search.intentTitle")}</summary>
            <p>{t("search.intentBoundary")}</p>
          </details>
        </section>
      )}
      {isLoading ? (
        <div className="marketplace-catalog-grid">
          {Array.from({ length: 8 }).map((_, i) => <Skeleton key={i} className="marketplace-product-skeleton" />)}
        </div>
      ) : isError ? (
        <SearchErrorState title={t("common.loadError")} hint={t("search.manualRecovery")} onRetry={() => refetch()} retryLabel={t("common.retry")} />
      ) : data?.items.length ? (
        <section aria-label={t("search.resultsRegion")} data-search-state="results" data-search-region="results" data-result-count={data.total}>
          <SearchResultGrid items={data.items} query={q} lang={lang} t={t} />
          {data.items.length <= 2 && <div className="search-results-end" data-search-end="results"><p>{t("search.resultsEnd", { count: data.items.length })}</p><div className="search-results-end-links"><Link to="/shop?sort=new">{t("search.browseCatalog")}</Link><Link to="/shops">{t("search.browseMerchants")}</Link></div></div>}
        </section>
      ) : q ? (
        <div data-search-state="empty">
          <section aria-label={t("search.resultsRegion")} data-search-region="results" data-result-count={data?.total ?? 0}>
            <div className="mb-8 rounded-2xl border border-action-100 bg-action-50/60 p-6">
            <div className="eyebrow">{t("search.scopeLabel")}</div>
            <h2 className="mt-2 font-sans text-2xl font-semibold text-ink">{t("search.noExact")}</h2>
            <p className="mt-2 text-ink-dim">{t("search.noExactSub")}</p>
            <p className="mt-2 text-sm text-ink-dim">{t("search.scopeDescription")}</p>
            {data?.did_you_mean && (
              <button type="button" className="mt-3 text-sm font-medium text-action-700 underline underline-offset-4" onClick={() => editQuery(data.did_you_mean || "")}>
                {t("search.didYouMean", { value: data.did_you_mean })}
              </button>
            )}
            <div className="mt-5 flex flex-wrap gap-2" aria-label={t("search.recoveryActions")}>
              {hasSearchFilters && <button type="button" className="btn-outline" onClick={clearSearchFilters}>{t("search.clearFilters")}</button>}
              <Link to="/shop" className="chip bg-white">{t("search.browseCategories")}</Link>
              <Link to="/shops" className="chip bg-white">{t("search.browseMerchants")}</Link>
            </div>
            </div>
          </section>
          {fallbackLoading ? (
            <div className="marketplace-catalog-grid">{Array.from({ length: 8 }).map((_, i) => <Skeleton key={i} className="marketplace-product-skeleton" />)}</div>
          ) : recommendationItems.length > 0 ? (
            <section aria-labelledby="search-recommendations-title" data-search-state="suggestions" data-search-region="recommendations">
              <h3 id="search-recommendations-title" className="mb-2 font-sans text-2xl font-semibold text-ink">{t(serverSuggestions.length ? "search.recommendationsTitle" : "search.catalogBrowseTitle")}</h3>
              <p className="mb-5 text-sm text-ink-dim">{serverSuggestions.length ? t("search.serverSuggestions") : t("search.catalogBrowseSub")}</p>
              <SearchResultGrid items={recommendationItems} query="" lang={lang} t={t} region="recommendations" showEvidence={false} />
              {recommendationItems.length <= 2 && <div className="search-results-end" data-search-end="recommendations"><p>{t("search.recommendationsEnd", { count: recommendationItems.length })}</p><div className="search-results-end-links"><Link to="/shop?sort=rating">{t("search.browseCatalog")}</Link><Link to="/shops">{t("search.browseMerchants")}</Link></div></div>}
            </section>
          ) : null}
        </div>
      ) : (
        <EmptyState title={t("common.empty")} hint={t("search.manualRecovery")} />
      )}
    </Container>
  );
}

export function AccountPage() {
  const { t } = useI18n();
  useSeo({ title: t("account.login"), noindex: true });
  const [tab, setTab] = useState<"login" | "register">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [showPassword, setShowPassword] = useState(false);
  const [capsLock, setCapsLock] = useState(false);
  const [code, setCode] = useState("");
  const [codeBusy, setCodeBusy] = useState(false);
  const [codeSeconds, setCodeSeconds] = useState(0);
  const [msg, setMsg] = useState("");
  const [success, setSuccess] = useState(false);
  const [busy, setBusy] = useState(false);
  const sess = useSession();
  const passwordReady = password.length >= 10 && /\p{Lu}/u.test(password)
    && /\p{N}/u.test(password) && /[^\p{L}\p{N}]/u.test(password);
  const failure = (err: unknown) => {
    const status = (err as ShopApiError)?.status;
    setSuccess(false);
    setMsg(t(status === 429 ? "auth.rateLimit" : status === 401 ? "auth.loginError" : "auth.error"));
  };
  useEffect(() => {
    if (codeSeconds <= 0) return;
    const timer = window.setInterval(() => setCodeSeconds(value => Math.max(0, value - 1)), 1000);
    return () => window.clearInterval(timer);
  }, [codeSeconds]);
  const requestCode = async () => {
    const target = email.trim();
    if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(target)) {
      setSuccess(false); setMsg(t("account.invalidEmail")); return;
    }
    setMsg(""); setCodeBusy(true);
    try {
      const result = await shopApi.requestEmailCode(target);
      setCodeSeconds(Math.max(1, Math.min(60, result.expires_in || 60)));
      setSuccess(true); setMsg(t("account.codeSent"));
    } catch (err) { failure(err); }
    finally { setCodeBusy(false); }
  };
  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (busy || (tab === "register" && !passwordReady)) return;
    setBusy(true); setMsg("");
    try {
      if (tab === "login") {
        await shopApi.login({ email: email.trim(), password });
        setSuccess(true); setMsg(t("account.loginSuccess"));
      } else {
        await shopApi.register({ email: email.trim(), password, tenant_name: email.split("@")[0], code });
        // Registration returns no session; require the normal login flow.
        setCode(""); setTab("login");
        setSuccess(true); setMsg(t("account.registerSuccess"));
      }
      setPassword(""); setShowPassword(false);
    } catch (err) { failure(err); }
    finally { setBusy(false); }
  };
  const shortcuts = [
    { to: "/orders", icon: Package, label: t("account.orders") },
    { to: "/wishlist", icon: Heart, label: t("wishlist.title") },
    { to: supportLink(), icon: Mail, label: t("support.messages") },
  ];
  if (sess.isLoggedIn) return <Container className="py-10 sm:py-16">
    <section className="account-home mx-auto max-w-4xl">
      <div className="flex flex-wrap items-center justify-between gap-5 border-b border-line pb-8">
        <div className="flex items-center gap-4"><span className="account-avatar"><UserRound aria-hidden="true" /></span>
          <div><p className="text-sm text-ink-dim">{t("auth.welcome")}</p><h1 className="mt-1 break-all text-xl font-semibold">{sess.email}</h1></div></div>
        <button className="btn-outline" onClick={sess.logout}>{t("account.logout")}</button>
      </div>
      <div className="mt-7 grid gap-4 sm:grid-cols-3">{shortcuts.map(({to, icon: Icon, label}) => <Link key={to} to={to} className="account-shortcut"><Icon aria-hidden="true" /><span>{label}</span><ArrowRight aria-hidden="true" className="ms-auto h-4 w-4 rtl:rotate-180" /></Link>)}</div>
      <Link to="/shop" className="btn-primary mt-8">{t("nav.shop")}<ArrowRight aria-hidden="true" className="h-4 w-4 rtl:rotate-180" /></Link>
    </section>
  </Container>;
  return <Container className="py-6 sm:py-12 lg:py-16">
    <div className="account-shell mx-auto max-w-6xl">
      <aside className="account-story">
        <Link to="/" className="inline-flex items-center gap-2 text-sm font-semibold tracking-wide"><span className="account-brand-icon"><Package aria-hidden="true" className="h-5 w-5" /></span>MAP Shop</Link>
        <div className="account-story-copy"><h1>{t("auth.hero")}</h1><p>{t("auth.heroSub")}</p></div>
        <div className="account-story-links">{shortcuts.map(({to, icon: Icon, label}) => <Link key={to} to={to}><span><Icon aria-hidden="true" className="h-5 w-5" /></span>{label}<ArrowRight aria-hidden="true" className="ms-auto h-4 w-4 rtl:rotate-180" /></Link>)}</div>
        <p className="mt-auto flex items-center gap-2 pt-8 text-xs text-blue-100"><ShieldCheck aria-hidden="true" className="h-4 w-4 shrink-0" />{t("account.guest")}</p>
      </aside>
      <section className="account-form-panel" aria-labelledby="account-form-title">
        <div className="account-tabs" aria-label={t("account.login")}>
          {(["login", "register"] as const).map(x => <button type="button" key={x} aria-pressed={tab === x} disabled={busy || codeBusy} onClick={() => { setTab(x); setMsg(""); setCode(""); setShowPassword(false); }} className={cn(tab === x && "is-active")}>{t(`account.${x}`)}</button>)}
        </div>
        <h2 id="account-form-title" className="mt-8 text-2xl font-semibold tracking-tight sm:text-3xl">{t(tab === "login" ? "auth.welcome" : "account.register")}</h2>
        <p className="mb-7 mt-3 text-sm leading-6 text-ink-dim">{t(tab === "login" ? "auth.signInHint" : "auth.registerHint")}</p>
        <form onSubmit={submit} className="space-y-5" aria-busy={busy}>
          <div><label htmlFor="account-email" className="mb-2 block text-sm font-medium">{t("account.email")}</label>
            <input id="account-email" className="input" required type="email" autoComplete="email" placeholder="name@example.com" dir="ltr" disabled={busy || codeBusy} value={email} onChange={e => { setEmail(e.target.value); setCode(""); }} /></div>
          {tab === "register" && <div><label htmlFor="account-code" className="mb-2 block text-sm font-medium">{t("account.code")}</label><div className="flex gap-2">
            <input id="account-code" className="input min-w-0 flex-1 tracking-[0.18em]" required inputMode="numeric" autoComplete="one-time-code" placeholder="000000" dir="ltr" disabled={busy} pattern="[0-9]{6}" maxLength={6} value={code} onChange={e => setCode(e.target.value.replace(/\D/g, "").slice(0, 6))} />
            <button type="button" className="btn-outline shrink-0 px-3" disabled={busy || codeBusy || codeSeconds > 0} onClick={requestCode}>{codeBusy ? t("account.codeSending") : codeSeconds > 0 ? t("account.codeRetryIn", { seconds: codeSeconds }) : t("account.sendCode")}</button>
          </div></div>}
          <div><label htmlFor="account-password" className="mb-2 block text-sm font-medium">{t("account.password")}</label><div className="relative">
            <input id="account-password" className="input pe-12" required type={showPassword ? "text" : "password"} autoComplete={tab === "login" ? "current-password" : "new-password"} minLength={tab === "register" ? 10 : undefined} disabled={busy} aria-describedby={tab === "register" ? "account-password-help" : undefined} value={password} onChange={e => setPassword(e.target.value)} onKeyUp={e => setCapsLock(e.getModifierState("CapsLock"))} onBlur={() => setCapsLock(false)} />
            <button type="button" className="absolute inset-y-0 end-0 flex w-12 items-center justify-center text-ink-dim" aria-label={t(showPassword ? "auth.hidePassword" : "auth.showPassword")} aria-pressed={showPassword} onClick={() => setShowPassword(value => !value)}>{showPassword ? <EyeOff aria-hidden="true" className="h-4 w-4" /> : <Eye aria-hidden="true" className="h-4 w-4" />}</button>
          </div>{tab === "register" && <p id="account-password-help" className={cn("mt-2 flex items-start gap-2 text-xs leading-5", passwordReady ? "text-success" : "text-ink-dim")}><CheckCircle2 aria-hidden="true" className="mt-0.5 h-4 w-4 shrink-0" />{t("auth.passwordHelp")}</p>}
          {capsLock && <p role="status" className="mt-2 text-xs text-amber-700">{t("auth.capsLock")}</p>}</div>
          {msg && <p className={cn("rounded-xl border p-3 text-sm leading-5", success ? "border-green-200 bg-green-50 text-green-800" : "border-red-200 bg-red-50 text-red-800")} role={success ? "status" : "alert"}>{msg}</p>}
          <button className="btn-primary w-full gap-2" type="submit" disabled={busy || codeBusy || (tab === "register" && (!passwordReady || code.length !== 6))}>{busy ? <Spinner /> : <LockKeyhole aria-hidden="true" className="h-4 w-4" />}{busy ? t("auth.working") : t(`account.${tab}`)}</button>
        </form>
        <div className="mt-5 text-center"><Link to="/contact" className="link-action text-sm">{t("auth.help")}</Link></div>
        <p className="mt-7 text-center text-xs leading-5 text-ink-faint">{t("auth.terms")} <Link to="/policy/terms" className="link-action">{t("policy.terms")}</Link> · <Link to="/policy/privacy" className="link-action">{t("policy.privacy")}</Link></p>
        <div className="mt-6 border-t border-line pt-6 text-center"><Link to="/shop" className="inline-flex items-center gap-2 text-sm font-medium text-action-700">{t("account.guest")}<ArrowRight aria-hidden="true" className="h-4 w-4 rtl:rotate-180" /></Link></div>
      </section>
    </div>
  </Container>;
}

function OrderActionButton({ label, busy, onClick }: { label: string; busy: boolean; onClick: () => void }) {
  return <button type="button" className="btn-outline" disabled={busy} onClick={onClick}>{busy ? "…" : label}</button>;
}

export function OrderDetailPage() {
  const { orderId } = useParams();
  const { t } = useI18n();
  const { isLoggedIn } = useSession();
  const queryClient = useQueryClient();
  const [action, setAction] = useState("");
  const [actionError, setActionError] = useState("");
  const [actionMessage, setActionMessage] = useState("");
  const [refundReason, setRefundReason] = useState("");
  const [refundAmount, setRefundAmount] = useState("");
  const [returnReason, setReturnReason] = useState("");
  const order = useQuery({
    queryKey: ["order-detail", orderId],
    queryFn: () => shopApi.getOrder(orderId as string),
    enabled: Boolean(isLoggedIn && orderId),
    retry: false,
  });
  const returns = useQuery({
    queryKey: ["order-returns", orderId],
    queryFn: async () => (await shopApi.getReturns()).returns.filter((item) => item.order_id === orderId),
    enabled: Boolean(isLoggedIn && orderId),
    retry: false,
  });

  useSeo({ title: order.data ? `#${order.data.order_no}` : t("order.details"), noindex: true });

  const refresh = async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["order-detail", orderId] }),
      queryClient.invalidateQueries({ queryKey: ["order-returns", orderId] }),
    ]);
  };
  const run = async (name: string, task: () => Promise<{ status?: string } | unknown>, success = true) => {
    setAction(name);
    setActionError("");
    setActionMessage("");
    try {
      const result = await task();
      await refresh();
      if (success) setActionMessage(t("order.actionSuccess", { status: (result as { status?: string })?.status || "updated" }));
    } catch (error) {
      setActionError((error as Error).message || t("order.actionError"));
    } finally {
      setAction("");
    }
  };
  const continuePayment = () => run("pay", async () => {
    const result = await shopApi.payOrder(orderId as string);
    if (result.paid) return { status: "paid" };
    if (!result.checkout_url) throw new Error(t("order.noResume"));
    window.location.assign(result.checkout_url);
    return result;
  }, false);

  if (!isLoggedIn) {
    return <Container className="py-16"><EmptyState headingLevel="h1" title={t("order.signInRequired")}><Link to="/account" className="btn-primary mt-4">{t("account.login")}</Link></EmptyState></Container>;
  }
  if (order.isLoading) return <Container className="py-12"><Spinner /></Container>;
  if (order.isError || !order.data) {
    return <Container className="py-12"><EmptyState title={t("order.notFound")}><Link to="/orders" className="btn-primary mt-4">{t("account.orders")}</Link></EmptyState></Container>;
  }
  const detail: OrderDetail = order.data;
  const localized = (key: string, fallback: string) => {
    const value = t(key);
    return value === key ? fallback : value;
  };
  const canCancel = detail.status === "pending_payment";
  const canRefund = REFUNDABLE_ORDER_STATUSES.has(detail.status) && detail.refund_request !== "pending";
  const canCancelRefund = detail.refund_request === "pending";
  const canConfirm = detail.status === "shipped" || detail.status === "partially_refunded";
  const canReturn = RETURNABLE_ORDER_STATUSES.has(detail.status);
  const refundableCents = Math.max(0, detail.total_cents - (detail.refunded_cents ?? 0));
  const doRefund = () => run("refund", () => shopApi.requestRefund(detail.id, {
    reason: refundReason.trim(),
    ...(refundAmount.trim() && Number(refundAmount) > 0 ? { amount_cents: Number(refundAmount) } : {}),
  }));
  const doReturn = () => run("return", () => shopApi.createReturn(detail.id, { reason: returnReason.trim() }));

  return (
    <Container className="py-8">
      <Breadcrumbs items={[{ label: t("account.orders"), to: "/orders" }, { label: `#${detail.order_no}` }]} />
      <div className="flex flex-wrap items-start justify-between gap-4">
        <div><h1 className="font-sans text-3xl text-ink">#{detail.order_no}</h1><p className="mt-1 text-sm text-ink-dim">{t("order.status")}: {detail.status}</p></div>
        <Link to="/orders" className="btn-ghost">{t("account.orders")}</Link>
      </div>
      <div className="mt-6 grid gap-6 lg:grid-cols-[1.3fr_1fr]">
        <section className="card-surface p-5">
          <h2 className="font-sans text-2xl text-ink">{t("order.items")}</h2>
          <SaleDelivery order={detail} />
          <ul className="mt-4 divide-y divide-line">
            {(detail.items ?? []).map((item, index) => <li key={`${item.product_name}-${index}`} className="flex items-start justify-between gap-4 py-3 text-sm"><span className="text-ink-dim">{item.product_name} × {item.qty}{item.variant_label ? ` · ${variantText(item.variant_label, t)}` : ""}</span><span className="text-ink">{money(item.unit_price_cents, detail.currency)}</span></li>)}
          </ul>
          <div className="mt-4 space-y-2 border-t border-line pt-4 text-sm">
            {detail.subtotal_cents != null && <div className="flex justify-between"><span>{t("order.subtotal")}</span><span>{money(detail.subtotal_cents, detail.currency)}</span></div>}
            {(["shipping", "tax", "duty", "brokerage"] as const).map((key) => {
              const charge = detail.charges?.[key];
              if (!charge) return null;
              const label = key === "shipping" ? t("order.shipping") : key[0].toUpperCase() + key.slice(1);
              const amount = charge.status === "confirmed" && charge.amount_cents != null
                ? money(charge.amount_cents, charge.currency || detail.currency) : "Not quoted";
              return <div key={key} className="border-b border-line pb-2" data-charge-status={charge.status} data-charge-source={charge.source} data-charge-currency={charge.currency}>
                <div className="flex justify-between"><span>{label}</span><span>{amount}</span></div>
                <div className="mt-1 text-[11px] text-ink-faint">{charge.status} · {charge.source} · {charge.currency}</div>
              </div>;
            })}
            <div className="flex justify-between font-medium text-ink"><span>{t("order.total")}</span><span>{money(detail.total_cents, detail.currency)}</span></div>
          </div>
        </section>
        <section className="card-surface p-5">
          <h2 className="font-sans text-2xl text-ink">{t("order.shipments")}</h2>
          {detail.fulfillment_summary && detail.fulfillment_summary.shipment_count > 0 && <p className="mt-3 text-sm text-ink-dim" data-testid="order-fulfillment-summary">{t("order.fulfillmentProgress", {
            delivered: String(detail.fulfillment_summary.delivered_shipment_count),
            total: String(detail.fulfillment_summary.shipment_count),
          })}</p>}
          {detail.shipments?.length ? <div className="mt-4 space-y-4">{detail.shipments.map((shipment, shipmentIndex) => {
            const exceptionEvent = shipment.events.find((event) => /exception|failed|delay|returned/i.test(event.description || ""));
            const exceptionReason = exceptionEvent?.description || (/exception|failed|returned/i.test(shipment.status) ? shipment.events[0]?.description : "");
            return <article key={shipment.id} className="rounded-xl border border-line p-3 text-sm" data-testid="order-shipment" data-shipment-status={shipment.status}>
              <p className="font-medium text-ink">Package {shipmentIndex + 1} · {shipment.carrier || t("order.unknownCarrier")} · {shipment.status}</p>
              {shipment.tracking_no
                ? <p className="mt-1 text-ink-dim" data-tracking-present="true">{t("order.tracking")}: {shipment.tracking_no}</p>
                : <p className="mt-1 text-ink-faint" data-tracking-present="false">{localized("order.trackingUnavailable", "Tracking not provided")}</p>}
              {shipment.items.length > 0 && <ul className="mt-2 space-y-1 text-xs text-ink-dim" data-testid="shipment-items">{shipment.items.map((item) => <li key={`${shipment.id}-${item.order_item_id}`}>{item.product_name} × {item.qty}</li>)}</ul>}
              {exceptionReason && <p className="mt-2 rounded border border-err/30 bg-err/10 p-2 text-xs text-err" role="alert" data-testid="shipment-exception">{localized("order.exceptionReason", "Exception reason")}: {exceptionReason}</p>}
              <ol className="mt-2 space-y-2 border-l border-line pl-3 text-xs text-ink-faint" data-testid="shipment-events">{shipment.events.map((event, index) => <li key={`${event.occurred_at}-${index}`}>
                <span className="font-medium text-ink-dim">{event.occurred_at ? new Date(event.occurred_at).toLocaleString() : localized("order.eventTimeUnavailable", "Time not provided")}</span>
                {event.location && ` · ${event.location}`}{event.description && ` · ${event.description}`}
              </li>)}</ol>
            </article>;
          })}</div> : <p className="mt-4 text-sm text-ink-faint">{t("order.noShipments")}</p>}
        </section>
      </div>
      {actionError && <p className="mt-5 rounded-xl border border-err/30 bg-err/10 p-3 text-sm text-err" role="alert">{actionError}</p>}
      {actionMessage && <p className="mt-5 rounded-xl border border-success/30 bg-success/10 p-3 text-sm text-success" role="status">{actionMessage}</p>}
      <section className="card-surface mt-6 p-5">
        {detail.refund_summary && <RefundSummaryPanel
          summary={detail.refund_summary}
          orderCurrency={detail.currency}
          formatMoney={money}
          labels={{
            title: t("order.refundSummary"), request: t("order.refundRequestStatus"),
            requestedAmount: t("order.refundRequestedAmount"), fullOrder: t("order.refundFullOrder"),
            providerVerified: t("order.refundProviderVerified"), providerPending: t("order.refundProviderPending"),
            verifiedAmount: t("order.refundVerifiedAmount"), noReceipt: t("order.refundNoReceipt"),
            currencyMismatch: t("order.refundCurrencyMismatch"),
          }}
        />}
        <h2 className="font-sans text-2xl text-ink">{t("order.actions")}</h2>
        <div className="mt-4 flex flex-wrap gap-3">
          {canCancel && <OrderActionButton label={t("order.cancel")} busy={action === "cancel"} onClick={() => run("cancel", () => shopApi.cancelOrder(detail.id))} />}
          {canConfirm && <OrderActionButton label={t("order.confirmReceipt")} busy={action === "confirm"} onClick={() => run("confirm", () => shopApi.confirmReceipt(detail.id))} />}
          {canRefund && <OrderActionButton label={t("order.requestRefund")} busy={action === "refund"} onClick={doRefund} />}
          {canCancelRefund && <OrderActionButton label={t("order.cancelRefund")} busy={action === "cancel-refund"} onClick={() => run("cancel-refund", () => shopApi.cancelRefund(detail.id))} />}
          {canReturn && <OrderActionButton label={t("order.requestReturn")} busy={action === "return"} onClick={doReturn} />}
          {detail.status === "pending_payment" && <OrderActionButton label={t("order.continuePayment")} busy={action === "pay"} onClick={continuePayment} />}
        </div>
        {canRefund && <div className="mt-5 grid gap-3 sm:grid-cols-2"><div><label className="text-xs text-ink-dim" htmlFor="refund-reason">{t("order.reason")}</label><textarea id="refund-reason" className="input mt-1 min-h-20" value={refundReason} onChange={(event) => setRefundReason(event.target.value)} /></div><div><label className="text-xs text-ink-dim" htmlFor="refund-amount">{t("order.amountOptional")}</label><input id="refund-amount" className="input mt-1" type="number" min="1" max={refundableCents} value={refundAmount} onChange={(event) => setRefundAmount(event.target.value)} /></div></div>}
        {canReturn && <div className="mt-5"><label className="text-xs text-ink-dim" htmlFor="return-reason">{t("order.returnReason")}</label><textarea id="return-reason" className="input mt-1 min-h-20 w-full" value={returnReason} onChange={(event) => setReturnReason(event.target.value)} /></div>}
        {!canCancel && !canConfirm && !canRefund && !canCancelRefund && !canReturn && detail.status !== "pending_payment" && <p className="mt-3 text-sm text-ink-faint">{t("order.noActions")}</p>}
      </section>
      <section className="card-surface mt-6 p-5"><h2 className="font-sans text-2xl text-ink">{t("order.returnHistory")}</h2>{returns.isError ? <p className="mt-3 text-sm text-err" role="alert">{t("order.historyUnavailable")}</p> : returns.data?.length ? <ul className="mt-3 space-y-2 text-sm">{returns.data.map((item) => <li key={item.id} className="flex flex-wrap justify-between gap-2"><span>{item.rma_no} · {item.reason || t("order.noReason")}</span><span className="text-ink-dim">{item.status} · {money(item.refund_amount_cents, detail.currency)}</span></li>)}</ul> : <p className="mt-3 text-sm text-ink-faint">{t("order.noReturns")}</p>}</section>
      <p className="mt-5 text-xs leading-5 text-ink-faint">{t("order.memberAuthority")}</p>
      <p className="mt-2 text-xs leading-5 text-ink-faint">{t("order.reviewRebuyUnavailable")}</p>
      <div className="mt-4 flex flex-wrap gap-3 text-sm"><SupportLink orderId={detail.id} /><Link to="/contact" className="link-action">{t("nav.contact")}</Link><Link to="/policy/returns" className="link-action">{t("policy.returns")}</Link></div>
    </Container>
  );
}

function OrderCard({ order, detail = false }: { order: OrderSummary; detail?: boolean }) {
  const { t } = useI18n();
  return (
    <article className="card-surface p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <strong className="text-ink">#{order.order_no}</strong>
        <span className="chip text-xs">{order.status}</span>
      </div>
      <p className="mt-2 text-sm text-ink-dim">{money(order.total_cents, order.currency)}</p>
      <SaleDelivery order={order} />
      {order.items?.length ? (
        <ul className="mt-3 space-y-1 text-sm text-ink-dim">
          {order.items.map((item, index) => <li key={`${item.product_name}-${index}`}>{item.product_name} × {item.qty}</li>)}
        </ul>
      ) : null}
      <div className="mt-4 flex flex-wrap gap-3 text-sm">
        {detail && <Link to={`/orders/${encodeURIComponent(order.id)}`} className="link-action">{t("order.details")}</Link>}
        <Link to="/contact" className="link-action">{t("nav.contact")}</Link>
        <Link to="/policy/returns" className="link-action">{t("policy.returns")}</Link>
      </div>
    </article>
  );
}

/** Minimal post-payment destination for both members and saved guest orders. */
export function OrdersPage() {
  const { t } = useI18n();
  useSeo({ title: t("account.orders"), noindex: true });
  const { isLoggedIn } = useSession();
  const [saved, setSaved] = useState(() => guestOrderStore.get());
  const [selected, setSelected] = useState(0);
  const [manualOrderNo, setManualOrderNo] = useState("");
  const [manualToken, setManualToken] = useState("");
  const memberOrders = useQuery({
    queryKey: ["my-orders"], queryFn: shopApi.getOrders, enabled: isLoggedIn, retry: false,
  });
  const access = saved[selected];
  const guestOrder = useQuery({
    queryKey: ["guest-order", access?.order_no],
    queryFn: () => shopApi.lookupGuestOrder(access.order_no, access.token),
    enabled: !isLoggedIn && Boolean(access), retry: false,
  });

  const restoreGuestOrder = (event: React.FormEvent) => {
    event.preventDefault();
    if (!manualOrderNo.trim() || !manualToken.trim()) return;
    guestOrderStore.save(manualOrderNo.trim(), manualToken.trim());
    const next = guestOrderStore.get();
    setSaved(next);
    setSelected(0);
    setManualOrderNo("");
    setManualToken("");
  };

  return (
    <Container className="py-8">
      <Breadcrumbs items={[{ label: t("account.orders") }]} />
      <h1 className="font-sans text-3xl text-ink">{t("account.orders")}</h1>
      {isLoggedIn ? (
        <section className="mt-6 space-y-3">
          {memberOrders.isLoading ? <Spinner /> : (memberOrders.data?.orders ?? []).length ? (
            memberOrders.data!.orders.map((row) => <OrderCard key={row.id} order={row} detail />)
          ) : <EmptyState title={t("common.empty")} hint="" />}
          {memberOrders.isError && <p className="text-sm text-err" role="alert">{(memberOrders.error as Error).message}</p>}
        </section>
      ) : (
        <section className="mt-6 grid gap-6 lg:grid-cols-[1.2fr_1fr]">
          <div>
            {saved.length ? (
              <div className="space-y-3">
                <div className="flex flex-wrap gap-2">
                  {saved.map((row, index) => (
                    <button key={row.order_no} type="button" className={cn("chip", selected === index && "bg-action-600 text-white border-action-600")}
                      onClick={() => setSelected(index)}>#{row.order_no}</button>
                  ))}
                </div>
                {guestOrder.isLoading ? <Spinner /> : guestOrder.data ? <OrderCard order={guestOrder.data} /> : null}
                {guestOrder.isError && <p className="text-sm text-err" role="alert">{(guestOrder.error as Error).message}</p>}
              </div>
            ) : <EmptyState title={t("common.empty")} hint="" />}
          </div>
          <form className="card-surface flex flex-col gap-3 p-5" onSubmit={restoreGuestOrder}>
            <p className="font-medium text-ink">{t("account.guest")}</p>
            <input className="input" required aria-label={t("account.orders")} placeholder={t("account.orders")} value={manualOrderNo} onChange={(event) => setManualOrderNo(event.target.value)} />
            <input className="input" required aria-label={t("account.password")} placeholder={t("account.password")} value={manualToken} onChange={(event) => setManualToken(event.target.value)} />
            <button className="btn-primary" type="submit">{t("account.orders")}</button>
          </form>
        </section>
      )}
    </Container>
  );
}

function SupportLink({ productId, orderId }: { productId?: string; orderId?: string }) {
  const { t } = useI18n();
  const location = useLocation();
  const query = new URLSearchParams(location.search);
  const destination = supportLink({ channel: "merchant", product_id: productId, order_id: orderId });
  new URLSearchParams(destination.split("?")[1]).forEach((value, key) => query.set(key, value));
  return (
    <Link className="link-action inline-flex items-center gap-2 py-2 text-sm" to={`${location.pathname}?${query}`}>
      {t("merchant.contactSeller")}
    </Link>
  );
}
