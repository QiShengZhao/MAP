import { ArrowRight, ChevronLeft, ChevronRight, Globe2, Scale, ShoppingBasket, Sparkles, Store, Truck } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import { Link } from "react-router-dom";
import { useI18n } from "@/i18n";
import { useSeo } from "@/seo/useSeo";
import { useCategories, useMarketplaceProducts } from "@/api/hooks";
import { DepartmentIcon } from "./DepartmentIcon";
import { Container, EmptyState, ProductCard, Skeleton } from "./ui";
import { RecentlyViewed, SavedSearches } from "./shopping";
import type { Category, Product } from "@/api/types";
import "../styles/home.css";

export function HomePage() {
  useSeo();
  return <HomeSections />;
}

function homeDepartments(categories: Category[] = []) {
  const roots = categories.filter(c => !c.parent_id);
  // Some catalog responses do not include counts. Keep those departments reachable.
  return roots.filter(c => c.product_count !== 0);
}

function SparseExploration({ to, items, categories }: { to: string; items: Product[]; categories: ReturnType<typeof useCategories> }) {
  const { t } = useI18n();
  const departments = homeDepartments(categories.data).slice(0, 3);
  return <aside className="marketplace-shelf-end" data-shelf-end="true" data-sparse-exploration aria-label={t("home.explore")}>
    <div className="marketplace-shelf-end-intro"><p className="eyebrow">{t("home.explore")}</p><h3>{t("home.shelfContinue")}</h3><p>{t("home.shelfSparse", { count: items.length })}</p></div>
    {departments.length > 0 && <nav className="marketplace-sparse-categories" aria-label={t("nav.categories")}>
      {departments.map(c => <Link key={c.id} to={`/c/${encodeURIComponent(c.slug || c.id)}`}><span className="marketplace-category-icon" aria-hidden="true"><DepartmentIcon category={c} /></span><span>{c.name}</span><span aria-hidden="true">↗</span></Link>)}
    </nav>}
    <div className="marketplace-shelf-end-links">
      <Link to={to}>{t("home.shelfContinue")} <span aria-hidden="true">→</span></Link>
      <Link to="/coverage"><span>{t("coverage.title")}</span><small>{t("coverage.sub")}</small></Link>
      <Link to="/shops"><span>{t("market.merchants")}</span><small>{t("market.merchantsHint")}</small></Link>
    </div>
  </aside>;
}

function ProductShelf({ title, to, items, loading, error, retry, categories }: { title: string; to: string; items: Product[]; loading: boolean; error: boolean; retry: () => void; categories: ReturnType<typeof useCategories> }) {
  const { t } = useI18n();
  const sparse = !loading && !error && items.length > 0 && items.length <= 2;
  return <section className={`marketplace-shelf${sparse ? " marketplace-shelf--sparse" : ""}`} aria-label={title} aria-busy={loading} data-shelf-density={sparse ? "sparse" : "full"} data-shelf-count={items.length}>
    <div className="marketplace-shelf-heading"><h2>{title}</h2><Link to={to} className="marketplace-shelf-action">{t("common.viewAll")} <ArrowRight size={16} aria-hidden /></Link></div>
    {loading ? <div className="marketplace-products" role="status" aria-label={t("common.loading")}>{Array.from({ length: 6 }, (_, i) => <Skeleton key={i} className="marketplace-product-skeleton" />)}</div>
      : error ? <div role="alert" className="marketplace-state"><p>{t("common.loadError")}</p><button className="btn-outline mt-3" onClick={retry}>{t("common.retry")}</button></div>
      : items.length ? sparse
        ? <div className="marketplace-sparse-layout"><div className="marketplace-products marketplace-products--sparse">{items.map(p => <ProductCard key={`${p.seller?.tenant_id ?? "platform"}:${p.id}`} p={p} />)}</div><SparseExploration to={to} items={items} categories={categories} /></div>
        : <div className="marketplace-products">{items.map(p => <ProductCard key={`${p.seller?.tenant_id ?? "platform"}:${p.id}`} p={p} />)}</div>
      : <EmptyState title={t("common.empty")} hint={t("search.manualRecovery")} />}
  </section>;
}

function HomeHero() {
  const { t } = useI18n();
  const base = `${import.meta.env.BASE_URL}images/marketplace/`;
  const sizes = "(max-width: 639px) 100vw, 61vw";
  return <section className="marketplace-intro" aria-labelledby="marketplace-title">
    <picture>
      <source type="image/avif" sizes={sizes}
        srcSet={`${base}global-marketplace-v2-640.avif 640w, ${base}global-marketplace-v2-1280.avif 1280w, ${base}global-marketplace-v2-1672.avif 1672w`} />
      <img className="marketplace-intro-art" src={`${base}global-marketplace-v2.jpg`}
        srcSet={`${base}global-marketplace-v2.jpg 1672w`} sizes={sizes}
        width={1672} height={941} alt="" aria-hidden="true" />
    </picture>
    <div className="marketplace-intro-copy">
      <p className="eyebrow"><Globe2 size={16} aria-hidden />{t("home.heroKicker")}</p>
      <h1 id="marketplace-title">{t("market.title")}</h1>
      <Link to="/shop" className="btn-primary">{t("home.heroCta")} <ArrowRight size={18} aria-hidden /></Link>
    </div>
  </section>;
}

function DepartmentRail({ categories }: { categories: ReturnType<typeof useCategories> }) {
  const { t } = useI18n();
  const departments = homeDepartments(categories.data);
  const rail = useRef<HTMLDivElement>(null);
  const [edges, setEdges] = useState({ start: true, end: true });
  useEffect(() => {
    const node = rail.current;
    if (!node) return;
    const update = () => {
      const offset = Math.abs(node.scrollLeft);
      const start = offset < 1, end = offset + node.clientWidth >= node.scrollWidth - 1;
      setEdges(previous => previous.start === start && previous.end === end ? previous : { start, end });
    };
    update();
    const resize = typeof ResizeObserver === "function" ? new ResizeObserver(update) : null;
    resize?.observe(node);
    node.addEventListener("scroll", update);
    return () => { resize?.disconnect(); node.removeEventListener("scroll", update); };
  }, [categories.data, categories.isError]);
  const move = (factor: number) => {
    const node = rail.current;
    if (!node) return;
    const direction = getComputedStyle(node).direction === "rtl" ? -1 : 1;
    node.scrollBy({ left: direction * factor * node.clientWidth * .85 });
  };
  if (categories.isLoading) return <div className="marketplace-category-loading" role="status" aria-label={t("common.loading")}>
    {Array.from({ length: 6 }, (_, i) => <Skeleton key={i} className="h-14" />)}
  </div>;
  if (categories.isError) return <div role="alert" className="marketplace-state">
    <p>{t("common.loadError")}</p><button className="btn-outline mt-2" onClick={() => categories.refetch()}>{t("common.retry")}</button>
  </div>;
  if (!departments.length) return <p className="marketplace-state marketplace-state-empty">{t("common.empty")}</p>;
  const overflow = !edges.start || !edges.end;
  return <nav className="marketplace-departments" aria-label={t("home.catTitle")}>
    {overflow && <button type="button" aria-label={t("market.previous")} onClick={() => move(-1)} disabled={edges.start}><ChevronLeft /></button>}
    <div className="marketplace-category-list" ref={rail}>
      {departments.map(c => <Link key={c.id} to={`/c/${encodeURIComponent(c.slug || c.id)}`}>
        <span className="marketplace-category-icon"><DepartmentIcon category={c} /></span>
        <bdi>{c.name}</bdi>
      </Link>)}
    </div>
    {overflow && <button type="button" aria-label={t("market.next")} onClick={() => move(1)} disabled={edges.end}><ChevronRight /></button>}
  </nav>;
}

function DiscoveryLinks({ hasDeals, hasRatings }: { hasDeals: boolean; hasRatings: boolean }) {
  const { t } = useI18n();
  const links = [
    { to: "/shop?sort=new", title: t("home.discoverNew"), icon: Sparkles },
    hasRatings ? { to: "/shop?sort=rating", title: t("shop.sortRating"), icon: Scale }
      : { to: "/compare", title: t("compare.title"), icon: Scale },
    hasDeals ? { to: "/sale", title: t("home.discoverDeals"), icon: ShoppingBasket }
      : { to: "/coverage", title: t("coverage.title"), icon: Truck },
  ];
  return <nav className="marketplace-discovery-links" aria-label={t("nav.shop")}>
    {links.map(({ to, title, icon: Icon }) => <Link key={to} to={to}>
      <Icon aria-hidden size={22} />{title}<ArrowRight aria-hidden size={18} />
    </Link>)}
  </nav>;
}

function MerchantSpotlight({ items }: { items: Product[] }) {
  const { t } = useI18n();
  const shops = new Map<string, string>();
  for (const { seller } of items) {
    if (seller?.store_slug && seller.store_name) shops.set(seller.store_slug, seller.store_name);
  }
  return <section className="marketplace-merchant-callout">
    <div><h2>{t("market.merchants")}</h2><p>{t("market.merchantsHint")}</p></div>
    <div className="marketplace-shop-links">
      {[...shops].slice(0, 3).map(([slug, name]) =>
        <Link key={slug} to={`/shop/${encodeURIComponent(slug)}`}><Store size={18} aria-hidden /><bdi>{name}</bdi></Link>)}
      <Link className="marketplace-shelf-action" to="/shops">{t("common.viewAll")} <ArrowRight size={16} aria-hidden /></Link>
    </div>
  </section>;
}

export function HomeSections() {
  const { t } = useI18n();
  const categories = useCategories();
  const latest = useMarketplaceProducts({ sort: "new", limit: 12 });
  const deals = useMarketplaceProducts({ on_sale: true, limit: 6 });
  const rated = useMarketplaceProducts({ sort: "rating", limit: 6 });
  const ratedItems = (rated.data?.items ?? []).filter(p => (p.rating?.count ?? 0) > 0);
  return <Container className="home-page">
    <HomeHero />
    <DepartmentRail categories={categories} />
    <div className="marketplace-discovery">
      <ProductShelf title={t("home.latestTitle")} to="/shop?sort=new" items={latest.data?.items ?? []}
        loading={latest.isLoading} error={latest.isError} retry={() => latest.refetch()} categories={categories} />
    </div>
    <DiscoveryLinks hasDeals={!!deals.data?.items.length} hasRatings={ratedItems.length > 0} />
    {(deals.isLoading || deals.isError || (deals.data?.items.length ?? 0) > 0) &&
      <ProductShelf title={t("sale.title")} to="/sale" items={deals.data?.items ?? []}
        loading={deals.isLoading} error={deals.isError} retry={() => deals.refetch()} categories={categories} />}
    <MerchantSpotlight items={latest.data?.items ?? []} />
    {(rated.isLoading || rated.isError || ratedItems.length > 0) &&
      <ProductShelf title={t("home.trendTitle")} to="/shop?sort=rating" items={ratedItems}
        loading={rated.isLoading} error={rated.isError} retry={() => rated.refetch()} categories={categories} />}
    <SavedSearches />
    <RecentlyViewed />
    <aside className="marketplace-delivery-note">
      <Truck aria-hidden /><div><Link to="/coverage">{t("coverage.title")}</Link><p>{t("home.heroSub")}</p></div>
    </aside>
  </Container>;
}
