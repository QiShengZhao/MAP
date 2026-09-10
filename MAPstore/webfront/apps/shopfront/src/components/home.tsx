import { Link } from "react-router-dom";
import { useI18n } from "@/i18n";
import { useSeo } from "@/seo/useSeo";
import { useCategories, useMarketplaceProducts } from "@/api/hooks";
import { categoryIcon, Container, EmptyState, ProductCard, Skeleton } from "./ui";
import { RecentlyViewed, SavedSearches } from "./shopping";
import type { Product } from "@/api/types";

export function HomePage() {
  useSeo();
  return <HomeSections />;
}

function ProductShelf({ title, to, items, loading, error, retry }: {
  title: string; to: string; items: Product[]; loading: boolean; error: boolean; retry: () => void;
}) {
  const { t } = useI18n();
  return <section className="marketplace-shelf" aria-label={title}>
    <div className="mb-4 flex items-center justify-between gap-4">
      <h2 className="text-xl font-semibold text-ink">{title}</h2>
      <Link to={to} className="shrink-0 text-sm link-action">{t("common.viewAll")} →</Link>
    </div>
    {loading ? <div className="marketplace-products">{Array.from({ length: 6 }, (_, i) => <Skeleton key={i} className="h-72" />)}</div>
      : error ? <div role="alert" className="rounded-lg border border-line p-5"><p>{t("common.loadError")}</p><button className="btn-outline mt-3" onClick={retry}>{t("common.retry")}</button></div>
      : items.length ? <div className="marketplace-products">{items.map(p => <ProductCard key={`${p.seller?.tenant_id ?? "platform"}:${p.id}`} p={p} />)}</div>
      : <EmptyState title={t("common.empty")} hint={t("search.manualRecovery")} />}
  </section>;
}

export function HomeSections() {
  const { t } = useI18n();
  const categories = useCategories();
  const latest = useMarketplaceProducts({ sort: "new", limit: 12 });
  const deals = useMarketplaceProducts({ on_sale: true, limit: 6 });
  const rated = useMarketplaceProducts({ sort: "rating", limit: 6 });
  const departments = (categories.data ?? []).filter(c => !c.parent_id);
  return <Container className="py-5 sm:py-6">
    <section className="marketplace-intro" aria-labelledby="marketplace-title">
      <img className="marketplace-intro-art" src={`${import.meta.env.BASE_URL}images/marketplace/global-discovery-v1.jpg`} width={1916} height={821} alt="" aria-hidden="true" fetchPriority="high" />
      <div className="marketplace-intro-copy">
        <p className="marketplace-wordmark">MAP <span>Shop</span></p>
        <h1 id="marketplace-title">{t("market.title")}</h1>
        <div className="marketplace-intro-actions">
          <Link to="/shop" className="btn-primary">{t("common.viewAll")} <span aria-hidden="true">→</span></Link>
          <Link to="/coverage" className="marketplace-coverage-link">{t("coverage.title")} <span aria-hidden="true">↗</span></Link>
        </div>
      </div>
    </section>
    <div className="marketplace-discovery">
      <aside className="marketplace-departments" aria-label={t("nav.categories")}>
        <h2 className="mb-2 px-2 font-semibold">{t("nav.categories")}</h2>
        {categories.isLoading ? <Skeleton className="h-64" /> : categories.isError ? <div role="alert"><p className="text-sm">{t("common.loadError")}</p><button className="btn-outline mt-2" onClick={() => categories.refetch()}>{t("common.retry")}</button></div> :
          <nav className="flex gap-1 overflow-x-auto lg:block lg:max-h-[570px] lg:overflow-y-auto">{departments.map(c => <Link key={c.id} to={`/c/${c.slug || c.id}`} className="flex shrink-0 items-center gap-2 rounded-md px-2 py-2 text-sm hover:bg-surface-100 hover:text-action-700"><span aria-hidden="true">{categoryIcon(c)}</span><span>{c.name}</span><span className="ms-auto hidden lg:inline" aria-hidden="true">›</span></Link>)}</nav>}
        {!categories.isLoading && !categories.isError && departments.length === 0 && <p className="px-2 py-3 text-sm text-ink-dim">{t("common.empty")}</p>}
        <Link to="/shop" className="mt-3 block px-2 text-sm link-action">{t("common.viewAll")} →</Link>
      </aside>
      <div className="min-w-0">
        <div className="marketplace-discovery-links">
          {[{ to: "/sale", title: t("sale.title") }, { to: "/shop?sort=new", title: t("shop.sortNew") }, { to: "/shop?sort=rating", title: t("shop.sortRating") }].map((link, index) => <Link key={link.to} to={link.to}><span className="marketplace-link-index" aria-hidden="true">0{index + 1}</span><span>{link.title}</span><span className="marketplace-link-arrow" aria-hidden="true">↗</span></Link>)}
        </div>
        <ProductShelf title={t("shop.sortNew")} to="/shop?sort=new" items={latest.data?.items ?? []} loading={latest.isLoading} error={latest.isError} retry={() => latest.refetch()} />
      </div>
    </div>
    <section className="my-6 flex flex-wrap items-center justify-between gap-4 rounded-lg border border-line bg-white p-5"><div><h2 className="text-xl font-semibold">{t("market.merchants")}</h2><p className="mt-1 text-sm text-ink-dim">{t("market.merchantsHint")}</p></div><Link className="btn-outline" to="/shops">{t("common.viewAll")} →</Link></section>
    <SavedSearches />
    <RecentlyViewed />
    {(deals.isLoading || deals.isError || (deals.data?.items.length ?? 0) > 0) && <ProductShelf title={t("sale.title")} to="/sale" items={deals.data?.items ?? []} loading={deals.isLoading} error={deals.isError} retry={() => deals.refetch()} />}
    {(rated.isLoading || rated.isError || rated.data?.items.some(p => (p.rating?.count ?? 0) > 0)) && <ProductShelf title={t("shop.sortRating")} to="/shop?sort=rating" items={(rated.data?.items ?? []).filter(p => (p.rating?.count ?? 0) > 0)} loading={rated.isLoading} error={rated.isError} retry={() => rated.refetch()} />}
  </Container>;
}
