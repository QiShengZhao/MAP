import { useState } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useParams, useSearchParams } from "react-router-dom";
import { useI18n } from "@/i18n";
import { localizedMarkets } from "@/i18n/markets";
import { shopApi } from "@/api/client";
import { useSeo } from "@/seo/useSeo";
import { pageUrl } from "@/seo/site";
import { buildBreadcrumbLd, buildBlogPostingLd } from "@/seo/schema";
import { BlogProductShelf } from "@/components/blog-product-shelf";
import { ContentLoadError } from "@/components/content";
import { CatalogControls, catalogParams } from "@/components/catalog-controls";
import { cn } from "@/lib/cn";
import {
  Breadcrumbs,
  Container,
  EmptyState,
  Img,
  ProductCard,
  RatingStars,
  SectionTitle,
  Skeleton,
  Spinner,
} from "@/components/ui";
import {
  useAllReviews,
  useBlogPost,
  useBlogPosts,
  useCreateReferral,
  useKits,
  useMarketplaceProducts,
  useSendContactMessage,
  useSession,
  useSubscribeNewsletter,
  useUnsubscribeNewsletter,
  useWishlist,
} from "@/api/hooks";

/* ============ 邮件偏好 / 退订 ============ */
export function EmailPreferencesPage() {
  const { t } = useI18n();
  const [email, setEmail] = useState("");
  const subscribe = useSubscribeNewsletter();
  const unsubscribe = useUnsubscribeNewsletter();
  const pending = subscribe.isPending || unsubscribe.isPending;
  useSeo({
    title: t("emailPrefs.title"),
    description: t("emailPrefs.description"),
    canonical: pageUrl("/email-preferences"),
    noindex: true,
  });
  return (
    <Container className="py-16">
      <div className="mx-auto max-w-xl rounded-3xl border border-line bg-white p-8 shadow-soft">
        <p className="eyebrow">{t("emailPrefs.privacyControl")}</p>
        <h1 className="mt-2 font-sans text-3xl text-ink">{t("emailPrefs.title")}</h1>
        <p className="mt-3 text-sm leading-relaxed text-ink-dim">
          {t("emailPrefs.description")}
        </p>
        <form
          className="mt-6 space-y-3"
          onSubmit={(event) => {
            event.preventDefault();
            if (email.trim()) {
              subscribe.reset();
              unsubscribe.mutate(email.trim());
            }
          }}
        >
          <label className="block text-sm font-medium text-ink" htmlFor="preference-email">
            {t("newsletter.placeholder")}
          </label>
          <input
            id="preference-email"
            className="input w-full"
            type="email"
            required
            autoComplete="email"
            value={email}
            onChange={(event) => setEmail(event.target.value)}
            placeholder={t("newsletter.placeholder")}
          />
          <div className="grid gap-2 sm:grid-cols-2">
            <button
              className="btn border border-line bg-white text-ink hover:border-action-300 disabled:opacity-60"
              disabled={pending || !email.trim()}
              type="button"
              onClick={() => {
                unsubscribe.reset();
                subscribe.mutate(email.trim());
              }}
            >
              {t("emailPrefs.enable")}
            </button>
            <button className="btn-primary disabled:opacity-60" disabled={pending} type="submit">
              {pending ? t("emailPrefs.pending") : t("emailPrefs.unsubscribe")}
            </button>
          </div>
        </form>
        {subscribe.isSuccess && <p className="mt-4 rounded-xl bg-success/10 p-3 text-sm text-success">{t("emailPrefs.enableSuccess")}</p>}
        {subscribe.isError && <p className="mt-4 rounded-xl bg-coral/10 p-3 text-sm text-coral">{(subscribe.error as Error).message}</p>}
        {unsubscribe.isSuccess && <p className="mt-4 rounded-xl bg-success/10 p-3 text-sm text-success">{t("emailPrefs.unsubscribeSuccess")}</p>}
        {unsubscribe.isError && <p className="mt-4 rounded-xl bg-coral/10 p-3 text-sm text-coral">{(unsubscribe.error as Error).message}</p>}
        <p className="mt-5 text-xs text-ink-faint">{t("emailPrefs.nonEnumeration")}</p>
      </div>
    </Container>
  );
}

/* ============ 关于我们 ============ */
export function AboutPage() {
  const { t, lang, langs } = useI18n();
  useSeo({
    title: t("nav.about"),
    description: t("about.seoDesc"),
  });
  return (
    <Container className="py-12">
      <SectionTitle eyebrow={t("about.eyebrow")} title={t("nav.about")} center />
      <div className="mx-auto max-w-3xl space-y-4 leading-relaxed text-ink-dim">
        {[...new Set([t("about.para1"), t("about.para2")])].map(text => <p key={text}>{text}</p>)}
        <p className="font-medium text-ink">{t("about.missionFull")}</p>
        <div className="flex flex-wrap items-center gap-4 border-t border-line pt-5">
          <span>{t("about.statLangs")} · {langs.length.toLocaleString(lang)}</span>
          <Link className="link-action" to="/coverage">{t("coverage.title")}</Link>
          <Link className="link-action" to="/policy/shipping">{t("policy.shipping")}</Link>
        </div>
      </div>
    </Container>
  );
}

/* ============ 联系我们 ============ */
export function ContactPage() {
  const { t } = useI18n();
  useSeo({ title: t("contact.title"), description: t("contact.sub") });
  const [name, setName] = useState("");
  const [email, setEmail] = useState("");
  const [message, setMessage] = useState("");
  const contact = useSendContactMessage();
  return (
    <Container className="py-12">
      <SectionTitle eyebrow={t("contact.eyebrow")} title={t("contact.title")} sub={t("contact.sub")} center />
      <div className="mb-8 text-center"><Link to="?support=platform" className="btn-primary">{t("support.platform")}</Link></div>
      <div className="mx-auto grid max-w-4xl gap-8 md:grid-cols-[1fr_1fr]">
        <form
          className="flex flex-col gap-3"
          onSubmit={(e) => {
            e.preventDefault();
            // 落到客服工单台（/v1/shop/contact），与售后报修同一个队列
            contact.mutate({ name, email, message });
          }}
        >
          <input className="input" required placeholder={t("contact.name")} value={name} onChange={(e) => setName(e.target.value)} />
          <input className="input" required type="email" placeholder={t("account.email")} value={email} onChange={(e) => setEmail(e.target.value)} />
          <textarea className="input min-h-32" required placeholder={t("contact.placeholder")} value={message} onChange={(e) => setMessage(e.target.value)} />
          <button className="btn-primary" disabled={contact.isPending}>{t("contact.send")}</button>
          {contact.isSuccess && <p className="text-sm text-success">✓ {t("checkout.success")}</p>}
          {contact.isError && <p className="text-sm text-err">{(contact.error as Error).message}</p>}
        </form>
        <div className="card-surface flex flex-col gap-3 p-6 text-sm">
          <div>
            <p className="font-medium text-ink">{t("account.email")}</p>
            <a className="link-action" href="mailto:support@metaflowing.com">
              support@metaflowing.com
            </a>
          </div>
          <div>
            <p className="font-medium text-ink">{t("contact.hours")}</p>
            <p className="text-ink-dim">{t("contact.hoursValue")}</p>
          </div>
          <div>
            <p className="font-medium text-ink">{t("contact.follow")}</p>
            <p className="text-ink-dim">Instagram · TikTok · Pinterest</p>
          </div>
        </div>
      </div>
    </Container>
  );
}

/* ============ FAQ ============ */
export function FaqPage() {
  const { t } = useI18n();
  useSeo({
    title: t("faq.title"),
    description: t("faq.seoDesc"),
  });
  const faqs = [
    { q: t("faq.q1"), a: t("faq.a1") },
    { q: t("faq.q2"), a: t("faq.a2") },
    { q: t("faq.q3"), a: t("faq.a3") },
    { q: t("faq.q4"), a: t("faq.a4") },
    { q: t("faq.q5"), a: t("faq.a5") },
  ];
  const [open, setOpen] = useState(0);
  return (
    <Container className="py-12">
      <SectionTitle eyebrow={t("faq.eyebrow")} title={t("faq.title")} center />
      <div className="mx-auto max-w-2xl divide-y divide-line border-y border-line">
        {faqs.map((f, i) => (
          <div key={i}>
            <button
              className="flex w-full items-center justify-between py-4 text-left font-medium text-ink"
              onClick={() => setOpen(i === open ? -1 : i)}
            >
              {f.q}
              <span className="text-action-600">{i === open ? "−" : "+"}</span>
            </button>
            {i === open && <p className="pb-4 text-sm text-ink-dim">{f.a}</p>}
          </div>
        ))}
      </div>
    </Container>
  );
}

/* ============ 政策页（数据驱动，按 slug 渲染；文案走 i18n 键） ============ */
const POLICIES: Record<string, { titleKey: string; bodyKeys: string[] }> = {
  terms: {
    titleKey: "policy.terms",
    bodyKeys: ["policy.termsBody1", "policy.termsBody2", "policy.termsBody3"],
  },
  privacy: {
    titleKey: "policy.privacy",
    bodyKeys: ["policy.privacyBody1", "policy.privacyBody2", "policy.privacyBody3"],
  },
  shipping: {
    titleKey: "policy.shipping",
    bodyKeys: ["policy.shippingBody1", "policy.shippingBody2", "policy.shippingBody3"],
  },
  returns: {
    titleKey: "policy.returns",
    bodyKeys: ["policy.returnsBody1", "policy.returnsBody2", "policy.returnsBody3"],
  },
};

export function PolicyPage() {
  const { t } = useI18n();
  const { slug } = useParams();
  const published = !!slug && Object.prototype.hasOwnProperty.call(POLICIES, slug);
  const p = published ? POLICIES[slug] : POLICIES.terms;
  const title = t(p.titleKey);
  useSeo({ title, description: t(p.bodyKeys[0]), noindex: !published });
  return (
    <Container className="py-12">
      <Breadcrumbs items={[{ label: t("nav.home"), to: "/" }, { label: title }]} />
      <SectionTitle eyebrow={t("policy.eyebrow")} title={title} />
      <div className="max-w-3xl space-y-4 leading-relaxed text-ink-dim">
        {p.bodyKeys.map((k, i) => (
          <p key={i}>{t(k)}</p>
        ))}
      </div>
      <div className="mt-8 flex flex-wrap gap-2">
        {Object.entries(POLICIES).map(([k, v]) => (
          <Link key={k} to={`/policy/${k}`} className={cn("chip", k === slug && "bg-action-600 text-white border-action-600")}>
            {t(v.titleKey)}
          </Link>
        ))}
      </div>
    </Container>
  );
}

/* ============ 配送范围 ============ */
export function CoveragePage() {
  const { t, lang } = useI18n();
  const zones = useQuery({
    queryKey: ["checkout-shipping-zones"], queryFn: shopApi.getShippingZones, staleTime: 300_000, retry: false,
  });
  const codes = new Set(zones.data?.zones?.flatMap(zone => zone.countries ?? []));
  const destinations = localizedMarkets(lang).filter(market => codes.has(market.code));
  useSeo({
    title: t("coverage.title"),
    description: t("coverage.seoDesc"),
    noindex: zones.isError || !destinations.length,
  });
  return (
    <Container className="py-12">
      <SectionTitle eyebrow={t("coverage.eyebrow")} title={t("coverage.title")} sub={t("policy.shippingBody1")} center />
      {zones.isLoading ? <p role="status">{t("common.loading")}</p>
        : zones.isError ? <ContentLoadError retry={zones.refetch} />
        : !destinations.length ? <EmptyState title={t("common.empty")} />
        : <ul className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-4">
          {destinations.map(({ code, name }) => (
            <li key={code} className="card-surface p-4 text-ink">{name}</li>
          ))}
        </ul>}
      <div className="mt-6 flex flex-wrap justify-center gap-4">
        <Link className="link-action" to="/policy/shipping">{t("policy.shipping")}</Link>
        <Link className="link-action" to="/contact">{t("nav.contact")}</Link>
      </div>
    </Container>
  );
}

/* ============ 教程 ============ */
export function TutorialsPage() {
  const { t } = useI18n();
  useSeo({
    title: t("tutorials.title"),
    description: t("tutorials.seoDesc"),
  });
  const tutorials = [
    { title: t("tutorials.t1"), desc: t("tutorials.d1"), icon: "📦" },
    { title: t("tutorials.t2"), desc: t("tutorials.d2"), icon: "🧾" },
    { title: t("tutorials.t3"), desc: t("tutorials.d3"), icon: "🌐" },
    { title: t("tutorials.t4"), desc: t("tutorials.d4"), icon: "🫧" },
  ];
  return (
    <Container className="py-12">
      <SectionTitle eyebrow={t("tutorials.eyebrow")} title={t("tutorials.title")} center />
      <div className="grid gap-4 sm:grid-cols-2">
        {tutorials.map((x) => (
          <div key={x.title} className="card-surface flex gap-4 p-5">
            <span className="text-3xl">{x.icon}</span>
            <div>
              <p className="font-medium text-ink">{x.title}</p>
              <p className="text-sm text-ink-dim">{x.desc}</p>
            </div>
          </div>
        ))}
      </div>
    </Container>
  );
}

/* ============ 推荐有礼 ============ */
export function ReferPage() {
  const { t } = useI18n();
  useSeo({ title: t("refer.title"), noindex: true });
  const refer = useCreateReferral();
  const session = useSession();
  const [email, setEmail] = useState(session.email || "");
  const [friend, setFriend] = useState("");
  const code = refer.data?.code || "";
  const link = code ? `${location.origin}/?ref=${encodeURIComponent(code)}` : "";
  const [copied, setCopied] = useState(false);
  const copy = () => {
    if (!link) return;
    navigator.clipboard?.writeText(link);
    setCopied(true);
    setTimeout(() => setCopied(false), 1500);
  };
  return (
    <Container className="py-12">
      <SectionTitle eyebrow="Refer a friend" title={t("refer.title")} sub={t("refer.sub")} center />
      <div className="mx-auto max-w-xl card-surface p-7">
        <p className="text-sm text-ink-dim">{t("refer.copy")}</p>
        <div className="mt-2 flex gap-2">
          <input className="input" readOnly value={link} placeholder={t("refer.copy")} />
          <button className="btn-primary whitespace-nowrap disabled:opacity-50" disabled={!link} onClick={copy}>
            {copied ? t("common.copied") : t("refer.copy")}
          </button>
        </div>
        <form
          className="mt-5 flex flex-col gap-3"
          onSubmit={(e) => {
            e.preventDefault();
            refer.mutate({ email: email.trim(), friend_email: friend.trim() });
          }}
        >
          <input
            className="input"
            required
            type="email"
            readOnly={session.isLoggedIn}
            placeholder={t("newsletter.placeholder")}
            value={email}
            onChange={(e) => setEmail(e.target.value)}
          />
          <input
            className="input"
            required
            type="email"
            placeholder={t("refer.friendEmail")}
            value={friend}
            onChange={(e) => setFriend(e.target.value)}
          />
          <button className="btn-ghost w-full disabled:opacity-60" disabled={refer.isPending} type="submit">
            {t("refer.invite")}
          </button>
          {refer.isSuccess && <p className="text-sm text-success">✓ {t("checkout.success")}</p>}
          {refer.isError && <p className="text-sm text-coral">{(refer.error as Error).message}</p>}
        </form>
      </div>
    </Container>
  );
}

/* ============ 礼盒套装 ============ */
export function KitsPage() {
  const { t } = useI18n();
  const { data, isLoading, isError, refetch } = useKits();
  useSeo({ title: t("kits.title"), description: t("kits.sub"), noindex: isError || !data?.items.length });
  return (
    <Container className="py-8">
      <Breadcrumbs items={[{ label: t("nav.shop"), to: "/shop" }, { label: t("kits.title") }]} />
      <SectionTitle title={t("kits.title")} sub={t("kits.sub")} />
      {isLoading ? (
        <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4">
          {Array.from({ length: 8 }).map((_, i) => <Skeleton key={i} className="h-80" />)}
        </div>
      ) : isError ? <ContentLoadError retry={refetch} /> : !data || data.items.length === 0 ? (
        <EmptyState title={t("kits.empty")} />
      ) : (
        <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4">
          {data.items.map((p) => <ProductCard key={p.id} p={p} />)}
        </div>
      )}
    </Container>
  );
}

/* ============ 特惠专区 ============ */
export function SalePage() {
  const { t } = useI18n();
  const [params] = useSearchParams();
  const { data, isLoading, isError, refetch } = useMarketplaceProducts({ ...catalogParams(params), on_sale: true });
  useSeo({ title: t("sale.title"), description: t("sale.sub"), noindex: isError || !data?.items.length });
  return (
    <Container className="py-8">
      <Breadcrumbs items={[{ label: t("nav.shop"), to: "/shop" }, { label: t("sale.title") }]} />
      <SectionTitle title={t("sale.title")} sub={t("sale.sub")} />
      <CatalogControls total={data?.total} category={false} currencies={data?.currencies || []} />
      {isLoading ? (
        <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4">
          {Array.from({ length: 8 }).map((_, i) => <Skeleton key={i} className="h-80" />)}
        </div>
      ) : isError ? <ContentLoadError retry={refetch} /> : !data || data.items.length === 0 ? (
        <EmptyState title={t("sale.empty")} />
      ) : (
        <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4">
          {data.items.map((p) => <ProductCard key={p.id} p={p} />)}
        </div>
      )}
    </Container>
  );
}

/* ============ 心愿单（登录走服务端，游客走 localStorage） ============ */
export function WishlistPage() {
  const { t } = useI18n();
  useSeo({ title: t("wishlist.title"), noindex: true });
  const { ids, products, isLoading, isError, syncFailed, retry } = useWishlist({ includeProducts: true });
  return (
    <Container className="py-8">
      <Breadcrumbs items={[{ label: t("wishlist.title") }]} />
      <SectionTitle title={t("wishlist.title")} />
      {isLoading && <div role="status" className="py-8 text-center"><Spinner /></div>}
      {(isError || syncFailed) && <div role="alert" className="mb-6">
        <p className="text-err">{isError ? t("common.loadError") : t("wishlist.syncFailed")}</p>
        <button type="button" className="btn-outline mt-3" onClick={retry}>{t("common.retry")}</button>
      </div>}
      {!isLoading && !isError && !syncFailed && ids.length === 0 && (
        <EmptyState title={t("wishlist.empty")} hint="">
          <Link to="/shop" className="btn-primary mt-4">
            {t("nav.shop")}
          </Link>
        </EmptyState>
      )}
      {!isLoading && !isError && products.length < ids.length && (
        <p role="status" className="mb-6 text-ink-dim">{t("product.notFoundHint")}</p>
      )}
      {products.length > 0 && (
        <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4">
          {products.map(p => <ProductCard key={p.id} p={p} />)}
        </div>
      )}
    </Container>
  );
}

/* ============ 用户评价（晒单） ============ */
export function ReviewsPage() {
  const { t } = useI18n();
  const { data, isLoading, isError, refetch } = useAllReviews();
  useSeo({ title: t("reviews.title"), description: t("reviews.sub"), noindex: isError || !data?.length });
  return (
    <Container className="py-8">
      <Breadcrumbs items={[{ label: t("reviews.title") }]} />
      <SectionTitle title={t("reviews.title")} sub={t("reviews.sub")} />
      {isLoading ? (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {Array.from({ length: 6 }).map((_, i) => <Skeleton key={i} className="h-32" />)}
        </div>
      ) : isError ? (
        <div className="rounded-2xl border border-err/30 bg-err/10 p-6 text-center" role="alert" data-review-state="error">
          <p className="font-sans text-lg font-semibold text-err">{t("common.loadError")}</p>
          <button type="button" className="btn-outline mt-4 border-err/40 text-err" onClick={() => void refetch()}>{t("common.retry")}</button>
        </div>
      ) : !data || data.length === 0 ? (
        <EmptyState title={t("reviews.empty")} />
      ) : (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {data.map((r) => (
            <div key={r.id} className="card-surface p-5">
              <div className="flex items-center justify-between">
                <span className="font-medium text-ink">{r.author ?? t("reviews.anonymous")}</span>
                <RatingStars value={r.rating} />
              </div>
              {r.title && <p className="mt-1 font-medium">{r.title}</p>}
              {r.body && <p className="mt-1 text-sm text-ink-dim">{r.body}</p>}
            </div>
          ))}
        </div>
      )}
    </Container>
  );
}

/* ============ 博客 / 品牌志（列表） ============ */
export function BlogPage() {
  const { t } = useI18n();
  const { data, isLoading, isError, refetch } = useBlogPosts();
  useSeo({
    title: t("blog.title"),
    description: t("blog.seoDesc"),
    noindex: isError || !data?.items.length,
  });
  return (
    <Container className="py-8">
      <SectionTitle eyebrow={t("blog.eyebrow")} title={t("blog.title")} center />
      {isLoading ? (
        <div className="grid gap-6 sm:grid-cols-2 lg:grid-cols-3">
          {Array.from({ length: 6 }).map((_, i) => <Skeleton key={i} className="h-72" />)}
        </div>
      ) : isError ? <ContentLoadError retry={refetch} /> : !data || data.items.length === 0 ? (
        <EmptyState title={t("blog.empty")} />
      ) : (
        <div className="grid gap-6 sm:grid-cols-2 lg:grid-cols-3">
          {data.items.map((b) => (
            <Link key={b.id} to={`/journal/${b.slug}`} className="group card-surface overflow-hidden transition-all hover:-translate-y-1 hover:shadow-lift">
              <div className="aspect-[16/10] bg-action-50">
                <Img src={b.cover_url} alt={b.title} className="h-full w-full" />
              </div>
              <div className="p-5">
                {b.tag && <span className="chip mb-2">{b.tag}</span>}
                <h3 className="font-sans text-xl text-ink group-hover:text-action-700">{b.title}</h3>
                {b.excerpt && <p className="mt-2 line-clamp-2 text-sm text-ink-dim">{b.excerpt}</p>}
                {b.author && <p className="mt-3 text-xs text-ink-faint">{t("blog.publishedBy", { author: b.author })}</p>}
              </div>
            </Link>
          ))}
        </div>
      )}
    </Container>
  );
}

/* ============ 博客文章详情 ============ */
export function BlogArticlePage() {
  const { slug } = useParams();
  const { t, lang } = useI18n();
  const { data: b, isLoading, isError } = useBlogPost(slug);
  const articleUrl = b?.slug && pageUrl(`/journal/${encodeURIComponent(b.slug)}`);
  useSeo({
    title: b?.title || t("blog.title"),
    description: b?.excerpt || b?.body?.slice(0, 240),
    image: b?.cover_url,
    type: "article",
    noindex: !articleUrl || !b?.title?.trim() || isError,
    canonical: articleUrl,
    jsonLd: b && articleUrl
      ? [
          buildBlogPostingLd(b, articleUrl, lang),
          buildBreadcrumbLd([
            { label: t("nav.home"), to: "/" },
            { label: t("blog.title"), to: "/journal" },
            { label: b.title },
          ]),
        ]
      : undefined,
  });
  if (isLoading) {
    return (
      <Container className="py-10">
        <Skeleton className="mb-4 h-4 w-48" />
        <Skeleton className="h-10 w-2/3" />
        <Skeleton className="mt-3 h-4 w-40" />
        <Skeleton className="my-6 aspect-[16/9] w-full rounded-2xl" />
        <div className="mx-auto max-w-3xl space-y-3">
          <Skeleton className="h-4 w-full" />
          <Skeleton className="h-4 w-11/12" />
          <Skeleton className="h-4 w-10/12" />
        </div>
      </Container>
    );
  }
  if (!b) return <Container className="py-16"><EmptyState title={t("blog.empty")} /></Container>;
  return (
    <Container className="py-10">
      <Breadcrumbs items={[{ label: t("blog.title"), to: "/journal" }, { label: b.title }]} />
      <article className="mx-auto max-w-3xl">
        <h1 className="font-sans text-4xl font-semibold text-ink">{b.title}</h1>
        {b.author && <p className="mt-3 text-sm text-ink-faint">{t("blog.publishedBy", { author: b.author })}</p>}
        {b.cover_url && <Img src={b.cover_url} alt={b.title} className="my-6 aspect-[16/9] w-full rounded-2xl" />}
        <div className="mt-4 space-y-4 leading-relaxed text-ink-dim">
          {b.body ? <p>{b.body}</p> : b.excerpt ? <p>{b.excerpt}</p> : <p>{t("blog.empty")}</p>}
        </div>
        <BlogProductShelf slug={b.slug} />
      </article>
    </Container>
  );
}

/* ============ 新增订阅组件（供首页/页脚复用） ============ */
export function Newsletter({ compact }: { compact?: boolean }) {
  const { t } = useI18n();
  const sub = useSubscribeNewsletter();
  const [email, setEmail] = useState("");
  return (
    <section className={cn("bg-action-700 text-action-50", compact ? "py-10" : "py-16")}>
      <Container className="text-center">
        <p className="eyebrow !text-action-200">{t("home.newsletterTitle")}</p>
        <h2 className="mt-2 font-sans text-3xl text-white">{t("home.newsletterTitle")}</h2>
        <p className="mx-auto mt-2 max-w-xl text-action-100">{t("home.newsletterSub")}</p>
        <form
          className="mx-auto mt-6 flex max-w-md gap-2"
          onSubmit={(e) => {
            e.preventDefault();
            if (email) sub.mutate(email);
          }}
        >
          <input
            className="input flex-1 border-0 bg-white/95 text-ink"
            type="email"
            required
            placeholder={t("newsletter.placeholder")}
            value={email}
            onChange={(e) => setEmail(e.target.value)}
          />
          <button className="btn bg-white text-action-700 hover:bg-action-50" type="submit">
            →
          </button>
        </form>
        {sub.isSuccess && <p className="mt-3 text-sm text-white">✓ {t("newsletter.success")}</p>}
        {sub.isError && <p className="mt-3 text-sm text-action-100">{(sub.error as Error).message}</p>}
      </Container>
    </section>
  );
}

/* ============ 404 ============ */
export function NotFoundPage() {
  const { t } = useI18n();
  useSeo({ title: `404 · ${t("common.notFound")}`, noindex: true });
  return (
    <Container className="py-24 text-center">
      <p className="font-sans text-7xl text-action-200">404</p>
      <h1 className="mt-4 font-sans text-3xl text-ink">{t("common.empty")}</h1>
      <Link to="/" className="btn-primary mt-6">
        {t("common.backToHome")}
      </Link>
    </Container>
  );
}
