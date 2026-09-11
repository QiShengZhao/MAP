import { Link, useParams, useSearchParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { useI18n } from "@/i18n";
import { shopApi } from "@/api/client";
import { useProducts } from "@/api/hooks";
import { useSeo } from "@/seo/useSeo";
import { CatalogControls, catalogParams } from "@/components/catalog-controls";
import { Container, ProductCard, Spinner, EmptyState, Skeleton } from "@/components/ui";
import { ConfiguredStorefront } from "@/storefront/content";

export function ShopPage() {
  const { slug = "" } = useParams();
  const { t, lang } = useI18n();
  const [params, setParams] = useSearchParams();
  const parsed = catalogParams(params);
  const shopQ = useQuery({
    queryKey: ["shop", slug, lang],
    queryFn: () => shopApi.getShop(slug),
    retry: false,
  });
  const { data: products, isLoading, isError: productsError, refetch: refetchProducts } = useProducts({ ...parsed, shop: slug }, shopQ.isSuccess);
  const shop = shopQ.data;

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
      <ConfiguredStorefront shop={shop} />
    <Container className="py-10">
      <Link to="/shops" className="mb-4 inline-block text-sm link-action">← {t("market.merchants")}</Link>
      <header className="flex flex-col items-center gap-3 text-center">
        {shop.store_logo && (
          <img src={shop.store_logo} alt={shop.store_name}
            className="h-16 w-16 rounded-2xl object-cover" />
        )}
        <h1 className="font-sans text-3xl font-semibold text-ink">{shop.store_name}</h1>
        {shop.description && <p className="max-w-xl text-sm text-ink-dim">{shop.description}</p>}
        <Link className="link-action text-sm" to={`/shop/${encodeURIComponent(slug)}/policy/returns`}>{t("policy.returns")}</Link>
        <Link className="link-action text-sm" to={`/shop/${encodeURIComponent(slug)}/journal`}>{t("blog.title")}</Link>
        <span className="rounded-full bg-action-50 px-3 py-1 text-xs text-action-700">
          {t("shop.productCount", { n: String(shop.product_count) })}
        </span>
      </header>
      <form className="my-6 flex max-w-xl gap-2" onSubmit={e => {
        e.preventDefault();
        const q = String(new FormData(e.currentTarget).get("q") || "").trim();
        const next = new URLSearchParams(params);
        if (q) next.set("q", q); else next.delete("q");
        next.delete("page"); setParams(next);
      }}>
        <input key={parsed.q || ""} name="q" defaultValue={parsed.q || ""} maxLength={128} className="input min-w-0 flex-1" aria-label={`${t("nav.search")} · ${shop.store_name}`} placeholder={t("common.searchPlaceholder")} />
        <button type="submit" className="btn-primary">{t("nav.search")}</button>
      </form>
      <CatalogControls total={products?.total} category={false} />
      <section className="mt-8 grid grid-cols-2 gap-4 pb-16 sm:grid-cols-3 lg:grid-cols-4">
        {(products?.items ?? []).map((p) => <ProductCard key={p.id} p={p} shop={slug} />)}
      </section>
      {isLoading && <div className="flex justify-center py-10"><Spinner /></div>}
      {productsError && (
        <EmptyState title={t("common.loadError")} hint="">
          <button type="button" className="btn-outline mt-3" onClick={() => refetchProducts()}>{t("common.retry")}</button>
        </EmptyState>
      )}
      {!isLoading && !productsError && (products?.items ?? []).length === 0 && (
        <EmptyState title={t("shop.empty")} hint="" />
      )}
    </Container>
    </>
  );
}
