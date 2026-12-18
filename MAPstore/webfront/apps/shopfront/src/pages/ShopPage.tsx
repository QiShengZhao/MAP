import { useRef } from "react";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { ArrowLeft, ChevronDown, Search, X } from "lucide-react";
import { useI18n } from "@/i18n";
import { shopApi } from "@/api/client";
import { useStorefrontCategories, useStorefrontProducts } from "@/api/hooks";
import { useSeo } from "@/seo/useSeo";
import { CatalogControls, catalogParams } from "@/components/catalog-controls";
import { MerchantMark } from "@/components/merchant-mark";
import { Container, ProductCard, Spinner, EmptyState, Skeleton } from "@/components/ui";
import { ConfiguredStorefront, usePublishedStorefront } from "@/storefront/content";
import { resolveSelfOperatedBrand, SelfOperatedBrandMasthead } from "@/storefront/self-operated-brands";
import { useShopping } from "@/state/shopping";

export function ShopPage() {
  const { slug = "" } = useParams();
  const { t, lang } = useI18n();
  const { country } = useShopping();
  const navigate = useNavigate();
  const categoryDialog = useRef<HTMLDialogElement>(null);
  const [params, setParams] = useSearchParams();
  const parsed = catalogParams(params);
  const shopQ = useQuery({
    queryKey: ["shop", slug, lang],
    queryFn: () => shopApi.getShop(slug),
    retry: false,
  });
  const requestedShopSlug = slug.trim().toLowerCase();
  const merchantSlug = (shopQ.data?.store_slug || requestedShopSlug).trim().toLowerCase();
  const storefrontPageQ = usePublishedStorefront(merchantSlug, country, lang, shopQ.isSuccess);
  const publishedModules = Array.isArray(storefrontPageQ.data?.modules)
    ? storefrontPageQ.data.modules.filter((module) => module.visibility?.enabled !== false)
    : [];
  const catalogRequested = params.get("catalog") === "1" || Boolean(parsed.q || parsed.category);
  const showDefaultCatalog = catalogRequested || storefrontPageQ.isError || (storefrontPageQ.isSuccess && publishedModules.length === 0);
  const categoriesQ = useStorefrontCategories(merchantSlug, shopQ.isSuccess && showDefaultCatalog);
  const productParams = Object.fromEntries(
    Object.entries({
      ...parsed,
      in_stock: parsed.in_stock ? "true" : undefined,
      currency: parsed.currency ?? undefined,
      shop: merchantSlug,
    }).filter(([, value]) => value !== null),
  ) as Record<string, string | number | undefined>;
  const { data: products, isLoading, isError: productsError, refetch: refetchProducts } = useStorefrontProducts(productParams, shopQ.isSuccess && showDefaultCatalog);
  const shop = shopQ.data;
  const selfOperatedBrand = resolveSelfOperatedBrand(shop);
  const categories = categoriesQ.data ?? [];
  const selectedCategory = categories.find(category => category.id === parsed.category)
    ?? categories.find(category => category.slug === parsed.category);
  const shortcuts = categories.filter(category => !category.parent_id && category.id !== selectedCategory?.id);
  const updateFilter = (name: "q" | "category", value?: string) => {
    const next = new URLSearchParams(params);
    if (value) next.set(name, value); else next.delete(name);
    next.delete("page");
    if (publishedModules.length) next.set("catalog", "1");
    setParams(next);
  };

  useSeo({
    // useSeo 会统一追加「 · MAP Shop」，这里只传店名
    title: shop?.store_name || undefined,
    description: shop?.description || undefined,
    type: "website",
  });

  if (shopQ.isLoading) {
    return (
      <Container className="py-10">
        <div className="flex flex-col items-center gap-4 text-center">
          <Skeleton className="h-16 w-16 rounded-2xl" />
          <Skeleton className="h-8 w-56" />
          <Skeleton className="h-4 w-80 max-w-full" />
        </div>
        <div className="mt-8 grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4">
          {Array.from({ length: 8 }).map((_, i) => <Skeleton key={i} className="h-80" />)}
        </div>
      </Container>
    );
  }
  if (shopQ.isError || !shop) {
    return (
      <Container className="py-10">
        <div className="py-20 text-center">
          <p className="text-lg text-ink-dim">{t("shop.notFound")}</p>
        </div>
      </Container>
    );
  }
  return (
    <div key={merchantSlug} data-shop-slug={merchantSlug} data-shop-tenant={shop.tenant_id}>
      <Container className="merchant-storefront">
        <nav className="merchant-store-links" aria-label={shop.store_name}>
          <Link to="/shops"><ArrowLeft size={16} aria-hidden="true" />{t("market.merchants")}</Link>
          <Link to={`/shop/${encodeURIComponent(merchantSlug)}/policy/returns`}>{t("policy.returns")}</Link>
          <Link to={`/shop/${encodeURIComponent(merchantSlug)}/journal`}>{t("blog.title")}</Link>
        </nav>
        <header className="merchant-store-header">
          <MerchantMark src={shop.store_logo} />
          <div className="merchant-store-identity">
            <h1><Link to={`/shop/${encodeURIComponent(merchantSlug)}`}><bdi>{shop.store_name}</bdi></Link></h1>
          </div>
          {(shop.description || selfOperatedBrand) && <details className="merchant-intro">
            <summary>{t("merchant.about")}</summary>
            {shop.description && <p dir="auto">{shop.description}</p>}
            {selfOperatedBrand && <SelfOperatedBrandMasthead brand={selfOperatedBrand} count={shop.product_count} />}
          </details>}
          <form className="merchant-store-search" role="search" aria-label={shop.store_name}
            key={merchantSlug} onSubmit={e => {
              e.preventDefault();
              const form = new FormData(e.currentTarget);
              const q = String(form.get("q") || "").trim();
              if (form.get("scope") === "market") {
                navigate(q ? `/search?${new URLSearchParams({ q })}` : "/shop");
              } else {
                updateFilter("q", q);
              }
            }}>
            <select name="scope" aria-label={t("merchant.scope")} defaultValue="store">
              <option value="store">{t("merchant.thisStore")}</option>
              <option value="market">{t("merchant.allStores")}</option>
            </select>
            <input key={parsed.q || ""} type="search" name="q" defaultValue={parsed.q || ""} maxLength={128} className="input min-w-0 flex-1"
              aria-label={t("common.searchPlaceholder")} placeholder={t("common.searchPlaceholder")} />
            <button type="submit" className="btn-primary" aria-label={t("nav.search")}><Search size={20} aria-hidden="true" /></button>
          </form>
        </header>
        {!showDefaultCatalog && <ConfiguredStorefront shop={shop} page={storefrontPageQ} />}
        {showDefaultCatalog && <>
          {categoriesQ.isSuccess && categoriesQ.data.length > 0 && (
            <nav className="merchant-category-nav" aria-label={t("nav.categories")} data-storefront-category-nav>
              <button type="button" aria-haspopup="dialog" onClick={() => categoryDialog.current?.showModal()}>
                {t("merchant.allCategories")}<ChevronDown size={15} aria-hidden="true" />
              </button>
              <div className="merchant-category-shortcuts" key={parsed.category}>
                {parsed.category && <button type="button" data-category-id={parsed.category} aria-pressed="true"
                  onClick={() => updateFilter("category")}>
                  <bdi>{selectedCategory?.name || parsed.category}</bdi><X size={15} aria-hidden="true" />
                </button>}
                {shortcuts.slice(0, 6).map(category => <button type="button" key={category.id}
                  data-category-id={category.id} aria-pressed="false" onClick={() => updateFilter("category", category.id)}>
                  <bdi>{category.name}</bdi>
                </button>)}
              </div>
              <dialog className="catalog-dialog merchant-category-dialog" ref={categoryDialog} aria-labelledby="merchant-category-heading">
                <div className="catalog-dialog-heading">
                  <h2 id="merchant-category-heading">{t("nav.categories")}</h2>
                  <button type="button" className="catalog-dialog-close" aria-label={t("common.close")}
                    onClick={() => categoryDialog.current?.close()}><X size={21} aria-hidden="true" /></button>
                </div>
                <div className="merchant-category-list">
                  <button type="button" aria-pressed={!parsed.category}
                    onClick={() => { categoryDialog.current?.close(); updateFilter("category"); }}>{t("common.viewAll")}</button>
                  {categories.map(category => <button type="button" key={category.id} data-category-id={category.id}
                    className={category.parent_id ? "merchant-subcategory" : undefined}
                    aria-pressed={selectedCategory?.id === category.id}
                    onClick={() => { categoryDialog.current?.close(); updateFilter("category", category.id); }}>
                    <bdi>{category.name}</bdi>
                  </button>)}
                </div>
              </dialog>
            </nav>
          )}
          {categoriesQ.isError && <div role="alert" data-storefront-category-state="unavailable" className="mb-5 flex flex-wrap items-center gap-3 text-sm text-ink-dim"><span>{t("common.loadError")}</span><button type="button" className="btn-outline px-3" onClick={() => categoriesQ.refetch()}>{t("common.retry")}</button></div>}
          <h2 className="merchant-results" aria-live="polite">
            {t("merchant.products")} <strong>{(products?.total ?? shop.product_count).toLocaleString(lang)}{products && products.total < shop.product_count ? ` / ${shop.product_count.toLocaleString(lang)}` : ""}</strong>
          </h2>
          <CatalogControls total={products?.total} category={false} />
          <div data-storefront-product-boundary="merchant-catalog">
            <section className="merchant-store-products" aria-label={shop.store_name} data-product-count={products?.items.length}>
              {(products?.items ?? []).map((p) => <ProductCard key={p.id} p={p} shop={merchantSlug} />)}
            </section>
            {isLoading && <div className="flex justify-center py-10"><Spinner /></div>}
            {productsError && (
              <div role="alert">
                <EmptyState title={t("common.loadError")} hint="">
                  <button type="button" className="btn-outline mt-3" onClick={() => refetchProducts()}>{t("common.retry")}</button>
                </EmptyState>
              </div>
            )}
            {!isLoading && !productsError && (products?.items ?? []).length === 0 && (
              <EmptyState title={shop.product_count > 0 ? t("search.noExact") : t("shop.empty")} hint="">
                {shop.product_count > 0
                  ? <button type="button" className="btn-outline mt-3" onClick={() => setParams(publishedModules.length ? { catalog: "1" } : {})}>{t("common.viewAll")}</button>
                  : <Link className="btn-outline mt-3" to="/shops">{t("market.merchants")}</Link>}
              </EmptyState>
            )}
          </div>
        </>}
      </Container>
    </div>
  );
}
