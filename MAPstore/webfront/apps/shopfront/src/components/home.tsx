import { useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import { useI18n } from "@/i18n";
import { useSeo } from "@/seo/useSeo";
import { useCategories, useProducts, useSubscribeNewsletter } from "@/api/hooks";
import { cn } from "@/lib/cn";
import { Container, SectionTitle, CategoryCard, ProductCard, CountdownTimer, Skeleton, CountUp } from "./ui";
import { BannerCarousel } from "./content";
import {
  Reveal,
  VideoBackground,
  ScrollyVideo,
  Marquee,
  EditorialSplit,
  HorizontalGallery,
  DEMO_VIDEOS,
} from "./experience";

// 首页为站点落地页，保持同步加载（不进懒加载 chunk），其余页面均按需分割。
export function HomePage() {
  useSeo();
  return <HomeSections />;
}

/** Apple Store 的商品入口密度 + Google Store 的场景导购，落在真实目录搜索上。 */
function CommerceHero() {
  const { t } = useI18n();
  const navigate = useNavigate();
  const [query, setQuery] = useState("");
  const { data: categories } = useCategories();
  const departments = (categories ?? []).filter((category) => !category.parent_id);
  const { data: products, isLoading } = useProducts({ sort: "new", limit: 2 });
  const starters = [t("home.aiPrompt1"), t("home.aiPrompt2"), t("home.aiPrompt3")];
  const submit = (value = query) => {
    const next = value.trim();
    navigate(next ? `/search?q=${encodeURIComponent(next)}` : "/shop");
  };

  return (
    <section className="relative overflow-hidden border-b border-line bg-[radial-gradient(circle_at_80%_10%,rgba(36,99,170,0.16),transparent_34%),linear-gradient(180deg,#f8fbff_0%,#ffffff_100%)] py-10 sm:py-14">
      <div className="pointer-events-none absolute -left-20 top-24 h-56 w-56 rounded-full border-[40px] border-cobalt-50/80" />
      <Container className="relative grid items-center gap-10 lg:grid-cols-[1.05fr_.95fr]">
        <div>
          <div className="mb-4 inline-flex items-center gap-2 rounded-full border border-cobalt-200 bg-white px-3 py-1.5 text-xs font-semibold text-cobalt-700 shadow-sm">
            <span className="relative flex h-2 w-2"><span className="absolute inline-flex h-full w-full animate-ping rounded-full bg-jade opacity-60" /><span className="relative inline-flex h-2 w-2 rounded-full bg-jade" /></span>
            {t("home.aiBadge")}
          </div>
          <h1 className="max-w-2xl font-serif text-4xl font-semibold leading-[1.08] text-ink sm:text-6xl">{t("home.shopHeroTitle")}</h1>
          <p className="mt-4 max-w-xl text-base leading-7 text-ink-dim sm:text-lg">{t("home.shopHeroSub")}</p>
          <form className="mt-7 rounded-2xl border border-cobalt-200 bg-white p-2 shadow-lift" onSubmit={(event) => { event.preventDefault(); submit(); }}>
            <div className="flex items-center gap-2">
              <span className="ml-3 flex h-9 w-9 shrink-0 items-center justify-center rounded-xl bg-cobalt-50 text-cobalt-700" aria-hidden="true">✦</span>
              <input value={query} onChange={(event) => setQuery(event.target.value)} placeholder={t("home.aiPlaceholder")} aria-label={t("home.aiPlaceholder")} className="min-w-0 flex-1 border-0 bg-transparent px-1 py-3 text-sm text-ink outline-none placeholder:text-ink-faint sm:text-base" />
              <button type="submit" className="btn-primary shrink-0 px-4 sm:px-6">{t("home.aiSubmit")}</button>
            </div>
          </form>
          <div className="mt-3 flex flex-wrap gap-2">
            {starters.map((starter) => <button key={starter} type="button" onClick={() => { setQuery(starter); submit(starter); }} className="chip bg-white text-xs transition-colors hover:border-cobalt-300 hover:text-cobalt-700">{starter}</button>)}
          </div>
        </div>

        <div className="rounded-[28px] border border-cobalt-100 bg-white/90 p-4 shadow-lift backdrop-blur sm:p-5">
          <div className="mb-4 flex items-end justify-between gap-4">
            <div><p className="eyebrow">{t("home.latestEyebrow")}</p><h2 className="mt-1 font-serif text-2xl font-semibold text-ink">{t("home.latestTitle")}</h2></div>
            <Link to="/shop?sort=new" className="shrink-0 text-sm font-medium link-cobalt">{t("common.viewAll")} →</Link>
          </div>
          {isLoading ? (
            <div className="grid grid-cols-2 gap-3"><Skeleton className="h-72 rounded-2xl" /><Skeleton className="h-72 rounded-2xl" /></div>
          ) : products?.items.length ? (
            <div className="grid grid-cols-2 gap-3">{products.items.map((product) => <ProductCard key={product.id} p={product} />)}</div>
          ) : (
            <div className="grid grid-cols-2 gap-3">
              {[
                { icon: "◇", title: t("home.discoverNew"), to: "/shop?sort=new" },
                { icon: "⌁", title: t("home.discoverDeals"), to: "/sale" },
                { icon: "◎", title: t("home.discoverPopular"), to: "/shop?sort=rating" },
                { icon: "✦", title: t("home.discoverGifts"), to: "/kits" },
              ].map((entry) => <Link key={entry.to} to={entry.to} className="group flex min-h-32 flex-col justify-between rounded-2xl bg-cobalt-50/70 p-4 transition-all hover:-translate-y-0.5 hover:bg-cobalt-100/70"><span className="text-2xl text-cobalt-600">{entry.icon}</span><span className="font-medium text-ink group-hover:text-cobalt-700">{entry.title} →</span></Link>)}
            </div>
          )}
        </div>
      </Container>
      {departments.length > 0 && <Container className="relative mt-9 flex gap-3 overflow-x-auto pb-2">{departments.slice(0, 12).map((category) => <Link key={category.id} to={`/c/${category.slug || category.id}`} className="chip shrink-0 bg-white px-4 py-2 text-sm shadow-sm hover:border-cobalt-300 hover:text-cobalt-700">{category.name}</Link>)}</Container>}
    </section>
  );
}

function VideoHero() {
  const { t } = useI18n();
  return (
    <VideoBackground src={DEMO_VIDEOS.hero} className="text-white">
      <div className="absolute inset-0 bg-gradient-to-r from-cobalt-900/75 via-cobalt-800/40 to-transparent" />
      <Container className="relative z-10 flex min-h-[78vh] items-center">
        <div className="max-w-xl">
          <div className="hero-enter mb-3 text-xs font-semibold uppercase tracking-[0.22em] text-cobalt-100" style={{ animationDelay: "120ms" }}>{t("home.heroKicker")}</div>
          <h1 className="hero-enter font-serif text-4xl font-semibold leading-tight drop-shadow-sm sm:text-6xl" style={{ animationDelay: "240ms" }}>{t("home.heroTitle")}</h1>
          <p className="hero-enter mt-4 max-w-md text-cobalt-50/90" style={{ animationDelay: "360ms" }}>{t("home.heroSub")}</p>
          <div className="hero-enter mt-7 flex flex-wrap items-center gap-3" style={{ animationDelay: "480ms" }}>
            <Link to="/shop" className="btn bg-white text-cobalt-800 hover:bg-cobalt-50">
              {t("home.heroCta")}
            </Link>
            <Link to="/coverage" className="btn border border-white/40 text-white hover:bg-white/10">
              {t("coverage.title")}
            </Link>
          </div>
          <div className="hero-enter mt-6 flex flex-wrap gap-x-5 gap-y-2 text-xs text-cobalt-50/80" style={{ animationDelay: "600ms" }}>
            <span>🌍 {t("home.trustShip")}</span>
            <span>🔒 {t("home.trustSecure")}</span>
            <span>↩ {t("home.trustReturns")}</span>
          </div>
        </div>
      </Container>
      <div className="absolute bottom-6 left-1/2 z-10 -translate-x-1/2 text-cobalt-50/70">
        <span className="block animate-bounce text-xs tracking-widest">↓</span>
      </div>
    </VideoBackground>
  );
}

export function CategoryShowcase() {
  const { t } = useI18n();
  const { data: cats, isLoading } = useCategories();
  const departments = (cats ?? []).filter((category) => !category.parent_id);
  return (
    <section className="py-14">
      <Container>
        <SectionTitle
          eyebrow={t("home.catEyebrow")}
          title={t("home.catTitle")}
          sub={t("home.catSub")}
          action={<Link to="/shop" className="text-sm font-medium link-cobalt">{t("common.viewAll")} →</Link>}
        />
        {isLoading ? (
          <div className="grid grid-cols-2 gap-4 sm:grid-cols-4 lg:grid-cols-8">
            {Array.from({ length: 8 }).map((_, i) => <Skeleton key={i} className="h-32" />)}
          </div>
        ) : departments.length === 0 ? (
          <div className="grid grid-cols-2 gap-4 sm:grid-cols-4">
            {[
              { icon: "◇", title: t("home.discoverNew"), to: "/shop?sort=new" },
              { icon: "⌁", title: t("home.discoverDeals"), to: "/sale" },
              { icon: "◎", title: t("home.discoverPopular"), to: "/shop?sort=rating" },
              { icon: "✦", title: t("home.discoverGifts"), to: "/kits" },
            ].map((entry) => <Link key={entry.to} to={entry.to} className="group rounded-2xl border border-line bg-white p-5 shadow-card transition-all hover:-translate-y-1 hover:shadow-lift"><span className="text-3xl text-cobalt-600">{entry.icon}</span><h3 className="mt-6 font-medium text-ink group-hover:text-cobalt-700">{entry.title}</h3></Link>)}
          </div>
        ) : (
          <Reveal stagger={55} className="grid grid-cols-2 gap-4 sm:grid-cols-4 lg:grid-cols-8">
            {departments.map((c) => <CategoryCard key={c.id} c={c} />)}
          </Reveal>
        )}
      </Container>
    </section>
  );
}

export function Promotions() {
  const { t } = useI18n();
  const [end] = useState(() => Date.now() + 1000 * 60 * 60 * 8 + 1000 * 60 * 23);
  const promos = [
    { title: t("home.flashTitle"), sub: t("home.endsIn"), to: "/sale", tone: "bg-cobalt-600 text-white" },
    { title: t("common.new"), sub: t("home.promoNewPerks"), to: "/shop?sort=new", tone: "bg-white text-cobalt-700 border border-cobalt-200" },
    { title: t("refer.title"), sub: t("home.promoReferPerks"), to: "/refer", tone: "bg-cobalt-50 text-cobalt-700 border border-cobalt-100" },
  ];
  return (
    <section className="bg-cobalt-50/60 py-14">
      <Container>
        <SectionTitle eyebrow={t("home.promoEyebrow")} title={t("home.promoTitle")} sub={t("home.promoSub")} />
        <div className="grid gap-5 md:grid-cols-3">
          <div className="flex flex-col justify-between gap-4 rounded-2xl bg-cobalt-600 p-6 text-white shadow-card">
            <div>
              <p className="text-xs uppercase tracking-widest text-cobalt-100">{t("home.flashTitle")}</p>
              <h3 className="mt-1 font-serif text-2xl">{t("home.promoFlash")}</h3>
              <p className="mt-1 text-sm text-cobalt-50/90">{t("home.endsIn")}</p>
            </div>
            <CountdownTimer to={end} />
            <Link to="/sale" className="btn mt-2 bg-white text-cobalt-800 hover:bg-cobalt-50">
              {t("common.viewAll")}
            </Link>
          </div>
          {promos.slice(1).map((p) => (
            <Link key={p.title} to={p.to} className={cn("flex flex-col justify-between gap-4 rounded-2xl p-6 shadow-card transition-transform hover:-translate-y-1", p.tone)}>
              <div>
                <p className="text-xs uppercase tracking-widest opacity-70">{p.sub}</p>
                <h3 className="mt-1 font-serif text-2xl">{p.title}</h3>
              </div>
              <span className="text-sm font-medium">{t("common.viewAll")} →</span>
            </Link>
          ))}
        </div>
      </Container>
    </section>
  );
}

export function TrendingNow() {
  const { t } = useI18n();
  const { data, isLoading } = useProducts({ sort: "rating", limit: 8 });
  const items = data?.items ?? [];
  if (isLoading) {
    return (
      <section className="py-14">
        <Container>
          <Skeleton className="mb-6 h-8 w-48" />
          <div className="flex gap-4 overflow-hidden">
            {Array.from({ length: 6 }).map((_, i) => <Skeleton key={i} className="h-80 w-[230px] shrink-0" />)}
          </div>
        </Container>
      </section>
    );
  }
  if (items.length === 0) return null;
  return (
    <HorizontalGallery
      eyebrow={t("home.trendStripEyebrow")}
      title={t("home.trendStripTitle")}
      items={items}
      to="/shop?sort=rating"
    />
  );
}

function AiShoppingGuide() {
  const { t } = useI18n();
  const steps = [
    { n: "01", icon: "⌁", title: t("home.aiStep1Title"), body: t("home.aiStep1Body") },
    { n: "02", icon: "◇", title: t("home.aiStep2Title"), body: t("home.aiStep2Body") },
    { n: "03", icon: "✓", title: t("home.aiStep3Title"), body: t("home.aiStep3Body") },
  ];
  return (
    <section className="py-16"><Container><div className="overflow-hidden rounded-[32px] bg-cobalt-900 text-white shadow-lift"><div className="grid lg:grid-cols-[.82fr_1.18fr]">
      <div className="relative flex flex-col justify-between overflow-hidden p-8 sm:p-10"><div className="absolute -right-24 -top-24 h-64 w-64 rounded-full border-[52px] border-white/5" /><div className="relative"><div className="text-xs font-semibold uppercase tracking-[0.2em] text-cobalt-200">{t("home.aiBadge")}</div><h2 className="mt-3 font-serif text-3xl font-semibold sm:text-4xl">{t("home.aiGuideTitle")}</h2><p className="mt-4 max-w-md leading-7 text-cobalt-100/85">{t("home.aiGuideSub")}</p></div><Link to={`/search?q=${encodeURIComponent(t("home.aiPrompt1"))}`} className="btn mt-8 w-fit bg-white text-cobalt-800 hover:bg-cobalt-50">{t("home.aiTry")} →</Link></div>
      <div className="grid gap-px bg-white/10 sm:grid-cols-3">{steps.map((step) => <div key={step.n} className="flex min-h-64 flex-col bg-cobalt-800/80 p-7"><div className="flex items-center justify-between text-cobalt-200"><span className="text-2xl">{step.icon}</span><span className="text-xs tracking-widest">{step.n}</span></div><h3 className="mt-auto font-serif text-xl font-semibold">{step.title}</h3><p className="mt-2 text-sm leading-6 text-cobalt-100/75">{step.body}</p></div>)}</div>
    </div></div></Container></section>
  );
}

function TrustBar() {
  const { t } = useI18n();
  const items = [
    { icon: "🌍", title: t("coverage.title"), sub: t("home.trustShip") },
    { icon: "🔒", title: t("home.trustSecure"), sub: t("home.trustPay") },
    { icon: "📦", title: t("home.trustTrack"), sub: t("home.trustDoor") },
    { icon: "💬", title: t("home.trustLangs"), sub: t("home.trustSupport") },
  ];
  return (
    <section className="border-y border-line bg-white py-10">
      <Container>
        <Reveal stagger={80} className="grid grid-cols-2 gap-6 sm:grid-cols-4">
          {items.map((it) => (
            <div key={it.title} className="flex items-center gap-3">
              <span className="text-2xl">{it.icon}</span>
              <div>
                <p className="font-medium text-ink">{it.title}</p>
                <p className="text-xs text-ink-dim">{it.sub}</p>
              </div>
            </div>
          ))}
        </Reveal>
      </Container>
    </section>
  );
}

/** 数据统计带：数字滚动 + 级联揭示（青花瓷主题的信任背书） */
function StatsBand() {
  const { t } = useI18n();
  const stats = [
    { value: 1, suffix: "", label: t("home.statCountries"), decimals: 0 },
    { value: 50, suffix: "k+", label: t("home.statCustomers"), decimals: 0 },
    { value: 4.9, suffix: "★", label: t("home.statRating"), decimals: 1 },
    { value: 1, suffix: "M+", label: t("home.statOrders"), decimals: 0 },
  ];
  return (
    <section className="bg-cobalt-50/60 py-12">
      <Container>
        <Reveal stagger={90} className="grid grid-cols-2 gap-8 lg:grid-cols-4">
          {stats.map((s) => (
            <div key={s.label} className="text-center">
              <p className="font-serif text-4xl font-semibold text-cobalt-700 sm:text-5xl">
                <CountUp to={s.value} suffix={s.suffix} decimals={s.decimals} />
              </p>
              <p className="mt-1 text-sm text-ink-dim">{s.label}</p>
            </div>
          ))}
        </Reveal>
      </Container>
    </section>
  );
}

function SocialFeed() {
  const { t } = useI18n();
  const tiles = ["#MAPShop", "@daily.ritual", t("home.feedCustomers"), t("home.feedBehind"), t("home.feedNewIn"), t("home.feedGift")];
  return (
    <section className="py-14">
      <Container>
        <SectionTitle eyebrow={t("home.feedTitle")} title={t("home.feedTitle")} sub={t("home.feedSub")} center />
        <div className="grid grid-cols-3 gap-3 sm:gap-4">
          {tiles.map((label, i) => (
            <div key={i} className={cn("flex aspect-square items-end rounded-2xl p-4 text-sm font-medium text-white shadow-card", i % 2 ? "bg-cobalt-500" : "bg-cobalt-700")}>
              {label}
            </div>
          ))}
        </div>
      </Container>
    </section>
  );
}

function Newsletter() {
  const { t } = useI18n();
  const subscribe = useSubscribeNewsletter();
  const [email, setEmail] = useState("");
  return (
    <section className="py-14">
      <Container>
        <Reveal>
          <div className="relative overflow-hidden rounded-3xl bg-gradient-to-br from-cobalt-700 to-cobalt-900 px-8 py-12 text-center text-white">
            <div className="absolute inset-0 opacity-20" style={{ backgroundImage: "radial-gradient(circle at 30% 30%, #fff 1px, transparent 1px)", backgroundSize: "26px 26px" }} />
            <div className="relative mx-auto max-w-xl">
              <h3 className="font-serif text-3xl">{t("home.newsletterTitle")}</h3>
              <p className="mt-2 text-cobalt-50/90">{t("home.newsletterSub")}</p>
              <form
                className="mx-auto mt-6 flex max-w-md gap-2"
                onSubmit={(e) => {
                  e.preventDefault();
                  if (!email.trim()) return;
                  subscribe.mutate(email.trim(), {
                    onSuccess: () => setEmail(""),
                  });
                }}
              >
                <input className="input bg-white/95" type="email" required placeholder={t("newsletter.placeholder")} value={email} onChange={(e) => setEmail(e.target.value)} />
                <button disabled={subscribe.isPending} className="btn shrink-0 bg-white text-cobalt-800 hover:bg-cobalt-50 disabled:opacity-60">{t("common.subscribe")}</button>
              </form>
              {subscribe.isSuccess && <p className="mt-3 text-sm text-white">✓ {t("newsletter.success")}</p>}
              {subscribe.isError && <p className="mt-3 text-sm text-cobalt-100">{(subscribe.error as Error).message}</p>}
            </div>
          </div>
        </Reveal>
      </Container>
    </section>
  );
}

export function HomeSections() {
  return (
    <>
      {/* Keep the landing page commerce-first. Brand/editorial modules belong on
          CMS pages; rendering all of them here pushed the catalog below the fold
          and repeated the same discovery/promotions message several times. */}
      <BannerCarousel />
      <CommerceHero />
      <Reveal>
        <CategoryShowcase />
      </Reveal>
      <TrendingNow />
      <Reveal>
        <Promotions />
      </Reveal>
      <TrustBar />
      <Newsletter />
    </>
  );
}
