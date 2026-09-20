import { Link, useNavigate } from "react-router-dom";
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

function SparseExploration({ to, items, categories }: { to: string; items: Product[]; categories: ReturnType<typeof useCategories> }) {
  const { t } = useI18n();
  const departments = (categories.data ?? []).filter(c => !c.parent_id).slice(0, 3);
  return <aside className="marketplace-shelf-end" data-shelf-end="true" data-sparse-exploration aria-label={t("home.explore")}>
    <div className="marketplace-shelf-end-intro"><p className="eyebrow">{t("home.explore")}</p><h3>{t("home.shelfContinue")}</h3><p>{t("home.shelfSparse", { count: items.length })}</p></div>
    {departments.length > 0 && <nav className="marketplace-sparse-categories" aria-label={t("nav.categories")}>
      {departments.map(c => <Link key={c.id} to={`/c/${c.slug || c.id}`}><span className="marketplace-category-icon" aria-hidden="true">{categoryIcon(c)}</span><span>{c.name}</span><span aria-hidden="true">↗</span></Link>)}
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
    <div className="marketplace-shelf-heading"><div><p className="eyebrow">{t("home.latestEyebrow")}</p><h2>{title}</h2></div><Link to={to} className="marketplace-shelf-action">{t("common.viewAll")} <span aria-hidden="true">↗</span></Link></div>
    {loading ? <div className="marketplace-products" role="status" aria-label={t("common.loading")}>{Array.from({ length: 6 }, (_, i) => <Skeleton key={i} className="marketplace-product-skeleton" />)}</div>
      : error ? <div role="alert" className="marketplace-state"><p>{t("common.loadError")}</p><button className="btn-outline mt-3" onClick={retry}>{t("common.retry")}</button></div>
      : items.length ? sparse
        ? <div className="marketplace-sparse-layout"><div className="marketplace-products marketplace-products--sparse">{items.map(p => <ProductCard key={`${p.seller?.tenant_id ?? "platform"}:${p.id}`} p={p} />)}</div><SparseExploration to={to} items={items} categories={categories} /></div>
        : <div className="marketplace-products">{items.map(p => <ProductCard key={`${p.seller?.tenant_id ?? "platform"}:${p.id}`} p={p} />)}</div>
      : <EmptyState title={t("common.empty")} hint={t("search.manualRecovery")} />}
  </section>;
}

function DiscoveryLinks() {
  const { t } = useI18n();
  const links = [{ to: "/shop?sort=new", title: t("home.discoverNew"), note: t("shop.sortNew") }, { to: "/shop?sort=rating", title: t("home.discoverPopular"), note: t("home.trendEyebrow") }, { to: "/sale", title: t("home.discoverDeals"), note: t("sale.title") }];
  return <nav className="marketplace-discovery-links" aria-label={t("nav.shop")}>
    {links.map((link, index) => <Link key={link.to} to={link.to}><span className="marketplace-link-index" aria-hidden="true">0{index + 1}</span><span className="marketplace-link-copy"><small>{link.note}</small><strong>{link.title}</strong></span><span className="marketplace-link-arrow" aria-hidden="true">↗</span></Link>)}
  </nav>;
}

function MarketplaceTrustRail() {
  const { t } = useI18n();
  const signals = [
    { index: "01", title: t("market.destination"), note: t("market.deliveryHint"), to: "/coverage" },
    { index: "02", title: t("policy.shipping"), note: t("market.estimateOnly"), to: "/coverage" },
    { index: "03", title: t("market.merchants"), note: t("market.merchantsHint"), to: "/shops" },
    { index: "04", title: t("compare.title"), note: t("home.discoverPopular"), to: "/compare" },
  ];
  return <nav className="marketplace-trust-rail" aria-label={t("home.trustTitle")}>
    {signals.map((signal) => <Link key={signal.index} to={signal.to} className="marketplace-trust-signal">
      <span className="marketplace-trust-index" aria-hidden="true">{signal.index}</span>
      <span><strong>{signal.title}</strong><small>{signal.note}</small></span>
      <span aria-hidden="true">↗</span>
    </Link>)}
  </nav>;
}

function HomeHero({ categories }: { categories: ReturnType<typeof useCategories> }) {
  const { t } = useI18n();
  const navigate = useNavigate();
  const departments = (categories.data ?? []).filter(c => !c.parent_id).slice(0, 6);
  const submitSearch = (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    const query = String(new FormData(event.currentTarget).get("q") ?? "").trim();
    navigate({ pathname: "/search", search: query ? `?${new URLSearchParams({ q: query }).toString()}` : "" });
  };
  return <section className="marketplace-intro marketplace-command" aria-labelledby="marketplace-title">
    <div className="marketplace-intro-copy"><div className="marketplace-command-title"><p className="eyebrow">{t("home.heroKicker")}</p><p className="marketplace-wordmark">MAP <span>Shop</span></p><h1 id="marketplace-title">{t("market.title")}</h1></div><p className="marketplace-intro-sub">{t("home.heroSub")}</p>
      <form className="marketplace-search" onSubmit={submitSearch} role="search"><label className="sr-only" htmlFor="home-search">{t("nav.search")}</label><input id="home-search" name="q" type="search" placeholder={t("common.searchPlaceholder")} autoComplete="off" /><button type="submit" className="btn-primary">{t("nav.search")} <span aria-hidden="true">↗</span></button></form>
      {departments.length > 0 && <nav className="marketplace-hero-categories" aria-label={t("nav.categories")}>
        <span>{t("nav.categories")}</span>{departments.map(category => <Link key={category.id} to={`/c/${category.slug || category.id}`}>{categoryIcon(category)} {category.name}</Link>)}
      </nav>}
      <div className="marketplace-intro-actions"><Link to="/shop" className="marketplace-text-link">{t("home.heroCta")} <span aria-hidden="true">→</span></Link><Link to="/coverage" className="marketplace-coverage-link">{t("coverage.title")} <span aria-hidden="true">↗</span></Link></div>
    </div>
  </section>;
}

function MarketplaceCampaignRail() {
  const campaigns = [
    { to: "/shop?sort=new", image: "marketplace-campaign-daily-v1.png", eyebrow: "日常精选", title: "为今天发现一件好物", note: "从新品与常用好物开始探索", tone: "daily" },
    { to: "/c/fashion", image: "marketplace-campaign-style-v1.png", eyebrow: "风格发现", title: "秋日质感，正在上新", note: "服饰、配件与生活方式灵感", tone: "style" },
    { to: "/sale", image: "marketplace-campaign-discovery-v1.png", eyebrow: "惊喜专区", title: "轻松发现更多选择", note: "浏览平台正在整理的优惠商品", tone: "discovery" },
    { to: "/c/home", image: "marketplace-campaign-home-v1.png", eyebrow: "居家焕新", title: "让日常更有新鲜感", note: "从家居到个护，一次逛齐", tone: "home" },
    { to: "/shop?sort=new", image: "marketplace-campaign-tech-v1.png", eyebrow: "数码上新", title: "把科技带进每一天", note: "探索平台正在上新的数码好物", tone: "tech" },
    { to: "/shop?sort=rating", image: "marketplace-campaign-beauty-v1.png", eyebrow: "美妆个护", title: "焕新你的日常仪式", note: "寻找适合自己的护理与美妆选择", tone: "beauty" },
    { to: "/shop", image: "marketplace-campaign-kitchen-v1.png", eyebrow: "厨房灵感", title: "好好吃饭，从好好挑选开始", note: "餐厨与日用好物集中发现", tone: "kitchen" },
    { to: "/shop", image: "marketplace-campaign-family-v1.png", eyebrow: "家庭优选", title: "给全家的安心选择", note: "母婴、玩具与家庭日用灵感", tone: "family" },
    { to: "/shop", image: "marketplace-campaign-outdoor-v1.png", eyebrow: "运动户外", title: "把周末带到更远的地方", note: "运动、出行与户外装备灵感", tone: "outdoor" },
    { to: "/shop", image: "marketplace-campaign-pet-v1.png", eyebrow: "宠物生活", title: "陪伴，也值得被好好挑选", note: "宠物日用与居家陪伴好物", tone: "pet" },
    { to: "/shop", image: "marketplace-campaign-craft-v1.png", eyebrow: "创意手作", title: "给灵感一个开始的理由", note: "文具、手作与兴趣用品发现", tone: "craft" },
    { to: "/shop", image: "marketplace-campaign-office-v1.png", eyebrow: "办公学习", title: "让专注从桌面开始", note: "办公与学习空间的实用选择", tone: "office" },
  ];
  return <section className="marketplace-campaigns" aria-label="精选主题">
    <div className="marketplace-campaigns-heading"><div><p className="eyebrow">现在就逛</p><h2>为你策展的发现方式</h2></div><Link to="/shop">浏览全部 <span aria-hidden="true">↗</span></Link></div>
    <div className="marketplace-campaign-track" data-campaign-rail="true">
      {campaigns.map((campaign) => <Link className={`marketplace-campaign marketplace-campaign--${campaign.tone}`} key={campaign.title} to={campaign.to}>
        <img src={`${import.meta.env.BASE_URL}images/marketplace/${campaign.image}`} width={1024} height={1280} alt="" />
        <span className="marketplace-campaign-copy"><small>{campaign.eyebrow}</small><strong>{campaign.title}</strong><em>{campaign.note}</em><b>立即探索 <span aria-hidden="true">→</span></b></span>
      </Link>)}
    </div>
  </section>;
}

function DepartmentRail({ categories }: { categories: ReturnType<typeof useCategories> }) {
  const { t } = useI18n();
  const departments = (categories.data ?? []).filter(c => !c.parent_id);
  return <aside className="marketplace-departments" aria-label={t("nav.categories")}><div className="marketplace-departments-heading"><div><p className="eyebrow">{t("home.catEyebrow")}</p><h2>{t("home.catTitle")}</h2></div><span aria-hidden="true">⌘</span></div>
    {categories.isLoading ? <div className="marketplace-category-loading" role="status" aria-label={t("common.loading")}><Skeleton className="h-10" /><Skeleton className="h-10" /><Skeleton className="h-10" /><Skeleton className="h-10" /></div> : categories.isError ? <div role="alert" className="marketplace-state"><p>{t("common.loadError")}</p><button className="btn-outline mt-2" onClick={() => categories.refetch()}>{t("common.retry")}</button></div> : departments.length ? <nav className="marketplace-category-list">{departments.map(c => <Link key={c.id} to={`/c/${c.slug || c.id}`}><span className="marketplace-category-icon" aria-hidden="true">{categoryIcon(c)}</span><span>{c.name}</span><span className="marketplace-category-arrow" aria-hidden="true">↗</span></Link>)}</nav> : <p className="marketplace-state marketplace-state-empty">{t("common.empty")}</p>}
    <Link to="/shop" className="marketplace-departments-footer">{t("common.viewAll")} <span aria-hidden="true">→</span></Link>
  </aside>;
}

export function HomeSections() {
  const { t } = useI18n();
  const categories = useCategories();
  const latest = useMarketplaceProducts({ sort: "new", limit: 12 });
  const deals = useMarketplaceProducts({ on_sale: true, limit: 6 });
  const rated = useMarketplaceProducts({ sort: "rating", limit: 6 });
  const ratedItems = (rated.data?.items ?? []).filter(p => (p.rating?.count ?? 0) > 0);
  return <Container className="home-page py-5 sm:py-8"><HomeHero categories={categories} /><MarketplaceCampaignRail /><MarketplaceTrustRail /><DiscoveryLinks /><div className="marketplace-discovery"><DepartmentRail categories={categories} /><div className="min-w-0"><ProductShelf title={t("home.latestTitle")} to="/shop?sort=new" items={latest.data?.items ?? []} loading={latest.isLoading} error={latest.isError} retry={() => latest.refetch()} categories={categories} /></div></div>
    <section className="marketplace-merchant-callout"><div><p className="eyebrow">{t("home.trustTitle")}</p><h2>{t("market.merchants")}</h2><p>{t("market.merchantsHint")}</p></div><Link className="btn-outline" to="/shops">{t("common.viewAll")} <span aria-hidden="true">↗</span></Link></section><SavedSearches /><RecentlyViewed />
    {(deals.isLoading || deals.isError || (deals.data?.items.length ?? 0) > 0) && <ProductShelf title={t("sale.title")} to="/sale" items={deals.data?.items ?? []} loading={deals.isLoading} error={deals.isError} retry={() => deals.refetch()} categories={categories} />}
    {(rated.isLoading || rated.isError || ratedItems.length > 0) && <ProductShelf title={t("home.trendTitle")} to="/shop?sort=rating" items={ratedItems} loading={rated.isLoading} error={rated.isError} retry={() => rated.refetch()} categories={categories} />}
  </Container>;
}
