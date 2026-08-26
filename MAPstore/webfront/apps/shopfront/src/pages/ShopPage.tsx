import { useParams } from "react-router-dom";
import { useQuery } from "@tanstack/react-query";
import { useI18n } from "@/i18n";
import { shopApi } from "@/api/client";
import { useProducts } from "@/api/hooks";
import { useSeo } from "@/seo/useSeo";
import { Container, ProductCard, Spinner, EmptyState, Skeleton } from "@/components/ui";

export function ShopPage() {
  const { slug = "" } = useParams();
  const { t } = useI18n();
  const shopQ = useQuery({
    queryKey: ["shop", slug],
    queryFn: () => shopApi.getShop(slug),
    retry: false,
  });
  const { data: products, isLoading, isError: productsError, refetch: refetchProducts } = useProducts({ shop: slug, page_size: 60 });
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
    <Container className="py-10">
      <header className="flex flex-col items-center gap-3 text-center">
        {shop.store_logo && (
          <img src={shop.store_logo} alt={shop.store_name}
            className="h-16 w-16 rounded-2xl object-cover" />
        )}
        <h1 className="font-serif text-3xl font-semibold text-ink">{shop.store_name}</h1>
        {shop.description && <p className="max-w-xl text-sm text-ink-dim">{shop.description}</p>}
        <span className="rounded-full bg-cobalt-50 px-3 py-1 text-xs text-cobalt-700">
          {t("shop.productCount", { n: String(shop.product_count) })}
        </span>
      </header>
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
  );
}
