import { Link, useParams, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { useI18n } from "@/i18n";
import { shopApi } from "@/api/client";
import { useStorefrontCategories, useStorefrontProducts } from "@/api/hooks";
import { useSeo } from "@/seo/useSeo";
import { CatalogControls, catalogParams } from "@/components/catalog-controls";
import { Container, ProductCard, Spinner, EmptyState, Skeleton } from "@/components/ui";
import { ConfiguredStorefront, usePublishedStorefront } from "@/storefront/content";
import { resolveSelfOperatedBrand, SelfOperatedBrandMasthead } from "@/storefront/self-operated-brands";
import { useShopping } from "@/state/shopping";

export function ShopPage() {
  const { slug = "" } = useParams();
  const { t, lang } = useI18n();
  const { country } = useShopping();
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
  const showDefaultCatalog = storefrontPageQ.isError || (storefrontPageQ.isSuccess && publishedModules.length === 0);
  const categoriesQ = useStorefrontCategories(merchantSlug, shopQ.isSuccess);
  const productParams = Object.fromEntries(
    Object.entries({
      ...parsed,
      in_stock: parsed.in_stock ? "true" : undefined,
      currency: parsed.currency ?? undefined,
      shop: merchantSlug,
    }).filter(([, value]) => value !== null),
  ) as Record<string, string | number | undefined>;
  const { data: products, isLoading, isError: productsError, refetch: refetchProducts } = useStorefrontProducts(productParams, shopQ.isSuccess);
  const shop = shopQ.data;
  const selfOperatedBrand = resolveSelfOperatedBrand(merchantSlug);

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
    <>
      {selfOperatedBrand && <Container className="pt-5"><SelfOperatedBrandMasthead brand={selfOperatedBrand} count={shop.product_count} /></Container>}
      <ConfiguredStorefront shop={shop} page={storefrontPageQ} />
    {showDefaultCatalog && <div data-shop-slug={merchantSlug} data-shop-tenant={shop.tenant_id}>
    <Container className="merchant-storefront py-10">
      <Link to="/shops" className="mb-4 inline-block text-sm link-action">← {t("market.merchants")}</Link>
      <header className="merchant-store-header">
        {shop.store_logo && (
          <img src={shop.store_logo} alt={shop.store_name}
            className="merchant-store-logo" />
        )}
        <div className="merchant-store-identity">
          <p className="eyebrow">MAP Shop</p>
          <h1>{shop.store_name}</h1>
          {shop.description && <p>{shop.description}</p>}
        </div>
        <div className="merchant-store-links">
          <Link className="link-action text-sm" to={`/shop/${encodeURIComponent(merchantSlug)}/policy/returns`}>{t("policy.returns")}</Link>
          <Link className="link-action text-sm" to={`/shop/${encodeURIComponent(merchantSlug)}/journal`}>{t("blog.title")}</Link>
        </div>
        <span className="merchant-store-count">
          {t("shop.productCount", { n: String(shop.product_count) })}
        </span>
      </header>
      <form className="merchant-store-search" onSubmit={e => {
        e.preventDefault();
        const q = String(new FormData(e.currentTarget).get("q") || "").trim();
        const next = new URLSearchParams(params);
        if (q) next.set("q", q); else next.delete("q");
        next.delete("page"); setParams(next);
      }}>
        <input key={parsed.q || ""} name="q" defaultValue={parsed.q || ""} maxLength={128} className="input min-w-0 flex-1" aria-label={`${t("nav.search")} · ${shop.store_name}`} placeholder={t("common.searchPlaceholder")} />
        <button type="submit" className="btn-primary">{t("nav.search")}</button>
      </form>
      {categoriesQ.isSuccess && categoriesQ.data.length > 0 && (
        <nav className="mb-5 flex flex-wrap items-center gap-2" aria-label={t("nav.categories")} data-storefront-category-nav>
          <button
            type="button"
            className={`btn-outline px-3 ${!parsed.category ? "border-primary text-primary" : ""}`}
            aria-pressed={!parsed.category}
            onClick={() => {
              const next = new URLSearchParams(params);
              next.delete("category");
              next.delete("page");
              setParams(next);
            }}
          >{t("common.viewAll")}</button>
          {categoriesQ.data.map(category => (
            <button
              type="button"
              key={category.id}
              data-category-id={category.id}
              className={`btn-outline px-3 ${parsed.category === category.id ? "border-primary text-primary" : ""}`}
              aria-pressed={parsed.category === category.id}
              onClick={() => {
                const next = new URLSearchParams(params);
                next.set("category", category.id);
                next.delete("page");
                setParams(next);
              }}
            >{category.parent_id ? `— ${category.name}` : category.name}</button>
          ))}
        </nav>
      )}
      {categoriesQ.isError && <div role="alert" data-storefront-category-state="unavailable" className="mb-5 flex flex-wrap items-center gap-3 text-sm text-ink-dim"><span>{t("common.loadError")}</span><button type="button" className="btn-outline px-3" onClick={() => categoriesQ.refetch()}>{t("common.retry")}</button></div>}
      <CatalogControls total={products?.total} category={false} />
      <div data-storefront-product-boundary="merchant-catalog">
        <section className="merchant-store-products" aria-label={t("shop.title")}>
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
          <EmptyState title={t("shop.empty")} hint="">
            <Link className="btn-outline mt-3" to="/shops">{t("market.merchants")}</Link>
          </EmptyState>
        )}
      </div>
    </Container>
    </div>}
    </>
  );
}
