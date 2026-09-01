import { useState, useEffect, useRef, type ReactNode } from "react";
import { useQuery } from "@tanstack/react-query";
import { Link, useNavigate, useParams, useSearchParams } from "react-router-dom";
import { useI18n } from "@/i18n";
import { useCart } from "@/state/cart";
import { trackFunnel } from "@/api/track";
import { useUI } from "@/state/ui";
import { useSeo } from "@/seo/useSeo";
import { pageUrl } from "@/seo/site";
import { buildProductLd, buildBreadcrumbLd } from "@/seo/schema";
import {
  useAskProductQuestion, useCategories, useCreateReview, useProduct, useProducts,
  useProductQa, useReviewableItems, useReviews, useSession, useWishlist,
} from "@/api/hooks";
import { shopApi } from "@/api/client";
import { guestOrderStore } from "@/api/session";
import type { CheckoutResult, OrderSummary } from "@/api/types";
import { cn } from "@/lib/cn";
import { analyticsSessionId, trackShopEvent } from "@/lib/analytics";
import { money } from "@/lib/format";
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
import { StickyBar, DEMO_VIDEOS } from "@/components/experience";

export function ShopPage() {
  const { t } = useI18n();
  useSeo({
    title: t("nav.shop"),
    description:
      "Browse the MAP Shop catalog in 22 languages — supported destinations, tracked delivery, and import charges are confirmed at checkout.",
  });
  const [params, setParams] = useSearchParams();
  const sort = params.get("sort") || "";
  const { data, isLoading, isError, refetch } = useProducts(sort ? { sort } : {});
  const sorts = [
    { k: "", label: t("shop.sortDefault") },
    { k: "new", label: t("shop.sortNew") },
    { k: "rating", label: t("shop.sortRating") },
    { k: "price_asc", label: t("shop.sortPriceAsc") },
  ];
  return (
    <Container className="py-6">
      <Breadcrumbs items={[{ label: t("nav.shop") }]} />
      <SectionTitle title={t("nav.shop")} sub={data ? `${data.total} ${t("nav.shop").toLowerCase()}` : ""} />
      <div className="mb-6 flex flex-wrap gap-2">
        {sorts.map((s) => (
          <button
            key={s.k}
            onClick={() => setParams(s.k ? { sort: s.k } : {})}
            className={cn("chip", sort === s.k && "bg-cobalt-600 text-white border-cobalt-600")}
          >
            {s.label}
          </button>
        ))}
      </div>
      {isLoading ? (
        <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4">
          {Array.from({ length: 12 }).map((_, i) => <Skeleton key={i} className="h-80" />)}
        </div>
      ) : isError ? (
        <EmptyState title={t("common.loadError")} hint="">
          <button type="button" className="btn-outline mt-3" onClick={() => refetch()}>{t("common.retry")}</button>
        </EmptyState>
      ) : !data || data.items.length === 0 ? (
        <EmptyState title={t("common.empty")} hint="Products will appear here once catalog data is connected." />
      ) : (
        <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4">
          {data.items.map((p) => <ProductCard key={p.id} p={p} />)}
        </div>
      )}
    </Container>
  );
}

export function CategoryPage() {
  const { slug } = useParams();
  const { t } = useI18n();
  const { data: cats, isLoading: categoriesLoading } = useCategories();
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
  const { data, isLoading, isError, refetch } = useProducts(cat ? { category: cat.id } : undefined,
    !categoriesLoading && Boolean(cat));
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
    <Container className="py-6">
      <Breadcrumbs items={[{ label: t("nav.shop"), to: "/shop" }, { label: cat?.name ?? slug ?? "" }]} />
      <SectionTitle title={cat?.name ?? t("nav.shop")} sub={cat?.description} />
      {childCategories.length > 0 && <div className="mb-8 flex flex-wrap gap-2">{childCategories.map((category) => <Link key={category.id} to={`/c/${category.slug || category.id}`} className="chip bg-white hover:border-cobalt-300 hover:text-cobalt-700">{category.name}</Link>)}</div>}
      {isLoading ? (
        <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4">
          {Array.from({ length: 8 }).map((_, i) => <Skeleton key={i} className="h-80" />)}
        </div>
      ) : isError ? (
        <EmptyState title={t("common.loadError")} hint="">
          <button type="button" className="btn-outline mt-3" onClick={() => refetch()}>{t("common.retry")}</button>
        </EmptyState>
      ) : !data || data.items.length === 0 ? (
        <EmptyState title={t("common.empty")} hint={t("shop.empty")} />
      ) : (
        <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4">
          {data.items.map((p) => <ProductCard key={p.id} p={p} />)}
        </div>
      )}
    </Container>
  );
}

export function ProductPage() {
  const { slug } = useParams();
  const [params] = useSearchParams();
  const shop = params.get("shop") || "";
  const { t } = useI18n();
  const { data: p, isLoading } = useProduct(slug, shop || undefined);
  const { data: reviews } = useReviews(slug, shop || undefined);
  const { data: qa } = useProductQa(slug, shop || undefined);
  const askQuestion = useAskProductQuestion(slug, shop || undefined);
  const { add } = useCart();
  const { openCart } = useUI();
  const navigate = useNavigate();
  const { has, toggle: toggleWish } = useWishlist();
  const [qty, setQty] = useState(1);
  const variants = p?.variants ?? [];
  const [selectedVariantId, setSelectedVariantId] = useState("");
  const selectedVariant = variants.find((variant) => variant.id === selectedVariantId)
    ?? variants.find((variant) => variant.in_stock)
    ?? variants[0];
  const hasVariants = variants.length > 0;
  const selectedInStock = hasVariants ? Boolean(selectedVariant?.in_stock) : Boolean(p?.in_stock);
  const selectedPrice = selectedVariant?.price_cents ?? p?.price_cents ?? 0;
  const lowStock = selectedInStock && (selectedVariant?.stock ?? p?.stock) != null
    && (selectedVariant?.stock ?? p?.stock ?? 0) <= 10;
  const [activeImg, setActiveImg] = useState(0);

  // 规格图切换后重置到首图，避免上一规格的图册索引越界。
  useEffect(() => { setActiveImg(0); }, [selectedVariant?.id]);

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

  const imgs = (() => {
    const gallery = p?.images?.length ? p.images.map((i) => i.url) : p?.image_url ? [p.image_url] : [];
    return selectedVariant?.image_url && !gallery.includes(selectedVariant.image_url)
      ? [selectedVariant.image_url, ...gallery] : gallery;
  })();
  const rating = p?.rating?.average ?? 0;

  // 必须声明在下面的早退之前——hooks 不能条件调用。依赖 p?.id 而非 p，
  // 避免 react-query 后台重取返回新对象引用时重复上报同一次浏览。
  useEffect(() => {
    if (p?.id) {
      trackFunnel("product_view", {
        product_id: p.id,
        meta: { slug: p.slug, price_cents: p.price_cents },
      });
    }
  }, [p?.id]);

  if (isLoading) {
    return (
      <Container className="py-6">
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
  if (!p) return <Container className="py-16"><EmptyState title={t("common.empty")} /></Container>;

  return (
    <Container className="py-6">
      <Breadcrumbs items={[{ label: t("nav.shop"), to: "/shop" }, { label: p.name }]} />
      <div className="grid gap-10 lg:grid-cols-2">
        <div>
          <div className="aspect-[4/5] overflow-hidden rounded-2xl bg-cobalt-50">
            <Img src={imgs[activeImg]} alt={p.name} priority className="h-full w-full" />
          </div>
          {imgs.length > 1 && (
            <div className="mt-3 flex gap-2">
              {imgs.map((u, i) => (
                <button type="button" key={i} aria-label={`${p.name} ${i + 1}`} onClick={() => setActiveImg(i)} className={cn("h-16 w-16 overflow-hidden rounded-xl border-2", i === activeImg ? "border-cobalt-600" : "border-line")}>
                  <Img src={u} alt="" className="h-full w-full" />
                </button>
              ))}
            </div>
          )}
          <div className="relative mt-3 aspect-video overflow-hidden rounded-2xl bg-cobalt-900">
            <video
              className="h-full w-full object-cover"
              src={DEMO_VIDEOS.product}
              controls
              preload="none"
              playsInline
              poster={imgs[0]}
              onError={(e) => {
                (e.currentTarget as HTMLVideoElement).style.display = "none";
              }}
            />
            <span className="pointer-events-none absolute bottom-2 left-3 text-xs font-medium text-white/90 drop-shadow">
              {t("product.watch")}
            </span>
          </div>
        </div>
        <div>
          <h1 className="font-serif text-3xl font-semibold text-ink">{p.name}</h1>
          {rating > 0 && (
            <div className="mt-2 flex items-center gap-2 text-sm text-cobalt-600">
              <RatingStars value={rating} />
              <span className="text-ink-faint">({p.rating?.count ?? 0} {t("product.reviews")})</span>
            </div>
          )}
          <div className="mt-4">
            <PriceTag cents={selectedPrice} compare={p.compare_at_price_cents} currency={p.currency} from={!selectedVariant && p.price_from} taxMode={p.display_mode} taxRateBps={p.tax_rate_bps} taxCollected={p.tax_collected} size="lg" />
          </div>
          {p.description && <p className="mt-4 leading-relaxed text-ink-dim">{p.description}</p>}

          {/* 库存 / 配送 / 退换 信任条 — 降低购买决策门槛 */}
          <ul className="mt-5 flex flex-col gap-2 text-sm text-ink-dim">
            <li className="flex items-center gap-2">
              <span className={selectedInStock ? "text-jade" : "text-err"}>{selectedInStock ? "✓" : "✕"}</span>
              {selectedInStock ? (lowStock ? t("product.lowStock", { n: selectedVariant?.stock ?? p.stock }) : t("product.inStock")) : t("common.outOfStock")}
            </li>
            <li className="flex items-center gap-2"><span className="text-jade">✓</span> {t("product.shipFast")}</li>
            <li className="flex items-center gap-2"><span className="text-jade">✓</span> {t("product.returnFree")}</li>
          </ul>

          {hasVariants && (
            <div className="mt-6 space-y-3" aria-label="Product options">
              <p className="text-sm font-medium text-ink">{t("product.specs")}</p>
              {(p.option_names?.length ? p.option_names : Array.from(new Set(variants.flatMap((variant) => Object.keys(variant.options ?? {}))))).map((name) => {
                const values = Array.from(new Set(variants.map((variant) => variant.options?.[name]).filter(Boolean))) as string[];
                return <div key={name}>
                  <p className="mb-1.5 text-xs text-ink-faint">{name}</p>
                  <div className="flex flex-wrap gap-2">
                    {values.map((value) => {
                      const variant = variants.find((candidate) => candidate.options?.[name] === value && Object.entries(selectedVariant?.options ?? {}).every(([key, selected]) => key === name || candidate.options?.[key] === selected));
                      const selected = selectedVariant?.options?.[name] === value;
                      return <button type="button" key={value} disabled={!variant?.in_stock}
                        onClick={() => variant && setSelectedVariantId(variant.id)}
                        className={cn("rounded-full border px-3 py-1.5 text-sm transition-colors", selected ? "border-cobalt-600 bg-cobalt-600 text-white" : "border-line text-ink hover:border-cobalt-300", !variant?.in_stock && "cursor-not-allowed opacity-40 line-through")}>
                        {value}
                      </button>;
                    })}
                  </div>
                </div>;
              })}
              {selectedVariant && <p className="text-xs text-ink-faint">SKU: {selectedVariant.sku || selectedVariant.id}</p>}
            </div>
          )}

          <div className="mt-6 flex items-center gap-3">
            <div className="flex items-center rounded-full border border-line" role="group" aria-label={t("cart.qty")}>
              <button type="button" aria-label={t("product.qtyDec")} onClick={() => setQty((q) => Math.max(1, q - 1))} className="px-3 py-2.5 text-ink-dim transition-colors hover:text-cobalt-700">−</button>
              <span className="w-8 text-center text-sm font-medium" aria-live="polite">{qty}</span>
              <button type="button" aria-label={t("product.qtyInc")} onClick={() => setQty((q) => q + 1)} className="px-3 py-2.5 text-ink-dim transition-colors hover:text-cobalt-700">+</button>
            </div>
            <button
              className="btn-primary flex-1"
              onClick={() => { add(p, qty, selectedVariant, shop); openCart(); }}
              disabled={!selectedInStock}
            >
              {selectedInStock ? t("product.addToCart") : t("common.outOfStock")}
            </button>
            <button
              type="button"
              aria-label={has(p.id) ? t("product.wishRemove") : t("product.wishSave")}
              aria-pressed={has(p.id)}
              onClick={() => toggleWish(p.id)}
              className={cn("flex h-11 w-11 shrink-0 items-center justify-center rounded-full border transition-colors", has(p.id) ? "border-cobalt-200 bg-cobalt-50 text-cobalt-600" : "border-line text-ink-dim hover:text-cobalt-700")}
            >
              <svg viewBox="0 0 24 24" className="h-5 w-5" fill={has(p.id) ? "currentColor" : "none"} stroke="currentColor" strokeWidth="2">
                <path d="M12 21s-7-4.5-9.5-8.5C.5 9 2 5.5 5.5 5.5c2 0 3.5 1.2 4.5 2.8C11 6.7 12.5 5.5 14.5 5.5 18 5.5 19.5 9 21.5 12.5 19 16.5 12 21 12 21z" strokeLinejoin="round" />
              </svg>
            </button>
          </div>

          <button
            className="btn-outline mt-3 w-full"
            disabled={!selectedInStock}
            onClick={() => { if (add(p, qty, selectedVariant, shop)) navigate("/checkout"); else openCart(); }}
          >
            {t("product.buyNow")}
          </button>
          {!selectedInStock && <p className="mt-3 text-sm text-err">{t("common.outOfStock")}</p>}

           <div className="mt-6">
            <Accordion title={t("product.details")} defaultOpen>
              <p>{p.description || t("common.empty")}</p>
            </Accordion>
            <Accordion title={t("product.shipping")}>
              <ul className="flex flex-col gap-1.5">
                <li>✓ {t("product.shipFast")}</li>
                <li>✓ {t("product.returnFree")}</li>
                <li>✓ {t("product.supportLangs")}</li>
              </ul>
            </Accordion>
            <Accordion title={t("product.specs")}>
              <p>{t("product.specsLine", { sku: p.id, currency: p.currency })}</p>
            </Accordion>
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
          <h2 className="font-serif text-2xl text-ink">{t("product.reviews")}</h2>
          {!reviews || reviews.length === 0 ? (
            <p className="mt-3 text-sm text-ink-dim">{t("common.empty")}</p>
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
                    <p className="mt-3 rounded-lg bg-cobalt-50 p-3 text-sm text-ink-dim">
                      <span className="font-medium text-cobalt-700">MAP Shop</span> · {r.reply}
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
          <h2 className="font-serif text-2xl text-ink">{t("faq.title")}</h2>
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
      <StickyBar p={p} variant={selectedVariant} onAdd={() => { if (add(p, qty, selectedVariant, shop)) openCart(); }} />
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
      {mutation.isSuccess && <p className="mt-2 text-xs text-jade">问题已提交审核。</p>}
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
      <p className="mt-6 rounded-xl bg-jade/10 p-4 text-sm text-jade">
        ✓ {t("product.reviewPendingReview")}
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
      <div className="flex items-center gap-2">
        {[1, 2, 3, 4, 5].map((n) => (
          <button
            key={n}
            type="button"
            aria-label={`${n}`}
            onClick={() => setRating(n)}
            className={cn("text-xl", n <= rating ? "text-cobalt-600" : "text-ink-faint")}
          >
            ★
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
        <span className={cn("text-cobalt-500 transition-transform", open && "rotate-45")}>＋</span>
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
      <h2 className="font-serif text-2xl text-ink">{t("product.related")}</h2>
      <div className="mt-4 grid grid-cols-2 gap-4">
        {items.map((p) => <ProductCard key={p.id} p={p} shop={shop} />)}
      </div>
    </section>
  );
}

export function CartPage() {
  const { t } = useI18n();
  useSeo({ title: t("cart.title"), noindex: true });
  const { items, subtotalCents, currency, shop, setQty, remove } = useCart();
  const navigate = useNavigate();
  return (
    <Container className="py-8">
      <h1 className="font-serif text-3xl text-ink">{t("cart.title")}</h1>
      {items.length === 0 ? (
        <EmptyState title={t("cart.empty")} hint="">
          <Link to="/shop" className="btn-primary mt-4">{t("nav.shop")}</Link>
        </EmptyState>
      ) : (
        <div className="mt-6 grid gap-8 lg:grid-cols-[1.6fr_1fr]">
          <ul className="flex flex-col gap-4">
            {items.map((i) => (
              <li key={i.id} className="card-surface flex gap-4 p-4">
                <div className="h-24 w-24 shrink-0 overflow-hidden rounded-xl bg-cobalt-50">
                  {i.image_url && <Img src={i.image_url} alt={i.name} className="h-full w-full" />}
                </div>
                <div className="flex flex-1 flex-col">
                  <Link to={`/product/${i.slug || i.productId}${i.shop ? `?shop=${encodeURIComponent(i.shop)}` : ""}`} className="font-medium text-ink hover:text-cobalt-700">{i.name}</Link>
                  {i.variant_label && <span className="text-xs text-ink-faint">{i.variant_label}{i.variant_sku ? ` · ${i.variant_sku}` : ""}</span>}
                  <span className="text-sm text-cobalt-700">{money(i.price_cents, i.currency)}</span>
                  <div className="mt-auto flex items-center gap-2">
                    <button type="button" aria-label={t("product.qtyDec")} className="h-7 w-7 rounded-full border border-line" onClick={() => setQty(i.id, i.qty - 1)}>−</button>
                    <span className="w-6 text-center text-sm">{i.qty}</span>
                    <button type="button" aria-label={t("product.qtyInc")} className="h-7 w-7 rounded-full border border-line" onClick={() => setQty(i.id, i.qty + 1)}>+</button>
                    <button type="button" className="ml-auto text-xs text-ink-faint hover:text-err" onClick={() => remove(i.id)}>{t("cart.remove")}</button>
                  </div>
                </div>
              </li>
            ))}
          </ul>
          <div className="card-surface h-fit p-5">
            <div className="flex items-center justify-between text-sm">
              <span className="text-ink-dim">{t("cart.subtotal")}</span>
              <span className="text-xl font-semibold text-cobalt-700">{money(subtotalCents, currency)}</span>
            </div>
            {shop && <p className="mt-2 text-xs text-ink-faint">本次结算仅包含当前店铺商品。</p>}
            <button className="btn-primary mt-4 w-full" onClick={() => navigate("/checkout")}>{t("cart.checkout")}</button>
            <Link to="/shop" className="mt-3 block text-center text-sm link-cobalt">{t("common.viewAll")}</Link>
          </div>
        </div>
      )}
    </Container>
  );
}

export function CheckoutPage() {
  const { t } = useI18n();
  useSeo({ title: t("checkout.title"), noindex: true });
  const { items, subtotalCents, currency, shop, clear } = useCart();
  const [done, setDone] = useState(false);
  const [order, setOrder] = useState<CheckoutResult | null>(null);
  const [submitError, setSubmitError] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const attemptKey = useRef("");
  const [form, setForm] = useState({ email: "", name: "", country: "", address: "", city: "" });
  const set = (k: keyof typeof form) => (e: any) => setForm((f) => ({ ...f, [k]: e.target.value }));
  const quoteItems = items.map((item) => `${item.productId}${item.variant_id ? `~${item.variant_id}` : ""}:${item.qty}`).join(",");
  const country = form.country.trim().toUpperCase();
  const quote = useQuery({
    queryKey: ["checkout-quote", country, quoteItems, shop],
    queryFn: () => shopApi.getShippingQuote(country, quoteItems, shop || undefined),
    enabled: country.length === 2 && items.length > 0,
    retry: false,
  });
  const paymentMethods = useQuery({
    queryKey: ["checkout-payment-methods", country, currency, shop],
    queryFn: () => shopApi.getPaymentMethods(country, currency, shop || undefined),
    enabled: country.length === 2,
    retry: false,
  });

  // 挂载即上报，而不是挂在两处 navigate("/checkout") 上——直接粘链接进来的
  // 访客同样要算进漏斗，否则 begin_checkout 会系统性少计。
  useEffect(() => {
    trackFunnel("begin_checkout", {
      meta: { item_count: items.length, subtotal_cents: subtotalCents, currency },
    });
  }, []);

  // A key is tied to one exact checkout intent.  Editing the address or basket
  // creates a new intent; a retry of the unchanged request uses the same key.
  useEffect(() => { attemptKey.current = ""; }, [quoteItems, form.email, form.name, country, form.address, form.city]);

  if (done) {
    return (
      <Container className="py-20 text-center">
        <div className="mx-auto mb-4 flex h-16 w-16 items-center justify-center rounded-full bg-cobalt-50 text-3xl">✓</div>
        <h1 className="font-serif text-3xl text-ink">{t("checkout.success")}</h1>
        <p className="mt-2 text-ink-dim">#{order?.order_no}</p>
        <div className="mt-6 flex justify-center gap-3">
          <Link to="/orders" className="btn-outline">{t("account.orders")}</Link>
          <Link to="/shop" className="btn-primary">{t("nav.shop")}</Link>
        </div>
      </Container>
    );
  }

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    if (submitting || !quote.data) return;
    setSubmitError("");
    setSubmitting(true);
    const payload = {
      guest_email: form.email,
      session_id: analyticsSessionId(),
      address: {
        name: form.name, country, line1: form.address,
        city: form.city, state: "", zip: "", phone: "", line2: "",
      },
      items: items.map((i) => ({ product_id: i.productId, variant_id: i.variant_id, qty: i.qty })),
      currency,
      shop: shop || undefined,
    };
    const meta = { item_count: items.length, subtotal_cents: subtotalCents, currency };
    try {
      if (!attemptKey.current) {
        attemptKey.current = crypto.randomUUID?.() || `checkout-${Date.now()}-${Math.random().toString(36).slice(2)}`;
      }
      const created = await shopApi.createOrder(payload, attemptKey.current);
      if (created.guest_token) guestOrderStore.save(created.order_no, created.guest_token);
      setOrder(created);
      // 后端返回收银台地址时，跳转前先记一笔——这一步之后访客就离开本站了，
      // 不记就无法区分「没进支付」和「进了支付没回来」。
      if (created?.checkout_url) {
        trackFunnel("payment_redirect", { order_id: created?.order_no || "", meta });
        clear();
        window.location.assign(created.checkout_url);
        return;
      }
      clear();
      setDone(true);
    } catch (err) {
      trackFunnel("payment_fail", { meta });
      setSubmitError((err as Error).message || "Unable to place your order. Please try again.");
    } finally {
      setSubmitting(false);
    }
  };

  const validForm = Boolean(form.email.trim() && form.name.trim() && country.length === 2 && form.city.trim() && form.address.trim());
  const canSubmit = validForm && Boolean(quote.data) && !quote.isFetching && !submitting;

  return (
    <Container className="py-8">
      <h1 className="font-serif text-3xl text-ink">{t("checkout.title")}</h1>
      {items.length === 0 ? (
        <EmptyState title={t("cart.empty")} />
      ) : (
        <form className="mt-6 grid gap-8 lg:grid-cols-[1.6fr_1fr]" onSubmit={submit}>
          <div className="flex flex-col gap-4">
            <input className="input" required type="email" autoComplete="email" aria-label={t("account.email")} placeholder={t("account.email")} value={form.email} onChange={set("email")} />
            <input className="input" required autoComplete="name" aria-label={t("checkout.name")} placeholder={t("checkout.name")} value={form.name} onChange={set("name")} />
            <div className="grid grid-cols-2 gap-4">
              <input className="input" required minLength={2} maxLength={2} autoComplete="country" aria-label={t("checkout.country")} placeholder={t("checkout.country")} value={form.country} onChange={set("country")} />
              <input className="input" required autoComplete="address-level2" aria-label={t("checkout.city")} placeholder={t("checkout.city")} value={form.city} onChange={set("city")} />
            </div>
            <input className="input" required autoComplete="address-line1" aria-label={t("checkout.address")} placeholder={t("checkout.address")} value={form.address} onChange={set("address")} />
          </div>
          <div className="card-surface h-fit p-5">
            <p className="mb-3 text-sm text-ink-dim">{items.length} {t("nav.cart").toLowerCase()}</p>
            <div className="flex items-center justify-between text-sm">
              <span className="text-ink-dim">{t("cart.subtotal")}</span>
              <span className="text-xl font-semibold text-cobalt-700">{money(subtotalCents, currency)}</span>
            </div>
            {quote.data && (
              <div className="mt-3 space-y-1 border-t border-line pt-3 text-sm text-ink-dim">
                <div className="flex justify-between"><span>{t("policy.shipping")} · {quote.data.zone}</span><span>{money(quote.data.shipping_fee_cents, quote.data.currency)}</span></div>
                <div className="flex justify-between"><span>{t("product.shipping")}</span><span>{quote.data.service_level || "Tracked standard"}</span></div>
                <div className="flex justify-between"><span>{t("policy.shipping")}</span><span>{quote.data.eta_min_business_days}-{quote.data.eta_max_business_days} business days</span></div>
                {quote.data.zone_details && quote.data.zone_details.free_shipping_threshold_cents > 0 && (
                  <p className="text-xs text-ink-faint">Free shipping at {money(quote.data.zone_details.free_shipping_threshold_cents, quote.data.currency)}{quote.data.zone_details.free_shipping_max_weight_g > 0 ? ` (up to ${quote.data.zone_details.free_shipping_max_weight_g}g)` : ""}.</p>
                )}
                {quote.data.tax.collected ? (
                  <div className="flex justify-between"><span>{t("price.taxCollected")}</span><span>{money(quote.data.tax.payable_cents, quote.data.currency)}</span></div>
                ) : (
                  <div className="rounded border border-amber-200 bg-amber-50 p-2 text-xs text-amber-900" role="note">
                    {t("checkout.dduDisclosure")}
                    {quote.data.tax.due_on_delivery_cents > 0 && (
                      <span className="mt-1 block">{t("checkout.estimatedDueOnDelivery", { amount: money(quote.data.tax.due_on_delivery_cents, quote.data.currency) })}</span>
                    )}
                  </div>
                )}
                <div className="flex justify-between font-medium text-ink"><span>{t("checkout.title")}</span><span>{money(quote.data.total_cents, quote.data.currency)}</span></div>
              </div>
            )}
            {quote.isError && country.length === 2 && <p className="mt-2 text-xs text-err">当前国家无法计算运费。</p>}
            {paymentMethods.data?.methods?.length ? (
              <div className="mt-4 border-t border-line pt-3">
                <p className="text-xs font-medium text-ink">可用支付方式</p>
                <div className="mt-2 flex flex-wrap gap-2">
                  {paymentMethods.data.methods.map((method) => (
                    <span key={method.code} className="chip text-xs">{method.display_name || method.code}</span>
                  ))}
                </div>
                <p className="mt-2 text-[11px] text-ink-faint">托管收银台将展示可用的支付方式。</p>
              </div>
            ) : null}
            {submitError && <p className="mt-3 text-sm text-err" role="alert">{submitError}</p>}
            <button className="btn-primary mt-4 w-full" type="submit" disabled={!canSubmit}>
              {submitting ? "提交中…" : t("checkout.placeOrder")}
            </button>
          </div>
        </form>
      )}
    </Container>
  );
}

export function SearchPage() {
  const { t } = useI18n();
  useSeo({ title: t("nav.search"), noindex: true });
  const [params] = useSearchParams();
  const q = params.get("q") || "";
  const { data, isLoading } = useProducts(q ? { q } : {});
  const noExactMatch = !!q && !isLoading && !!data && data.items.length === 0;
  const { data: fallback, isLoading: fallbackLoading } = useProducts(
    { sort: "rating", limit: 8 },
    noExactMatch,
  );
  useEffect(() => {
    // 等列表回来再报，才能带上 results_count。未知用后端默认 -1；
    // 0 是「零命中」，必须等 total 到了才能写。
    if (!q || isLoading || !data) return;
    trackShopEvent("search", { query: q, results_count: data.total });
  }, [q, isLoading, data]);
  return (
    <Container className="py-8">
      <Breadcrumbs items={[{ label: t("nav.search") }]} />
      <SectionTitle title={t("nav.search")} sub={q ? `“${q}”` : ""} />
      {isLoading ? (
        <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4">
          {Array.from({ length: 8 }).map((_, i) => <Skeleton key={i} className="h-80" />)}
        </div>
      ) : !data || data.items.length === 0 ? (
        <div>
          <div className="mb-8 rounded-2xl border border-cobalt-100 bg-cobalt-50/60 p-6">
            <div className="eyebrow">{t("home.aiBadge")}</div>
            <h2 className="mt-2 font-serif text-2xl font-semibold text-ink">{t("search.noExact")}</h2>
            <p className="mt-2 text-ink-dim">{t("search.noExactSub")}</p>
            <div className="mt-4 flex flex-wrap gap-2">
              <Link to="/shop?sort=new" className="chip bg-white">{t("home.discoverNew")}</Link>
              <Link to="/shop?sort=rating" className="chip bg-white">{t("home.discoverPopular")}</Link>
              <Link to="/sale" className="chip bg-white">{t("home.discoverDeals")}</Link>
              <Link to="/kits" className="chip bg-white">{t("home.discoverGifts")}</Link>
            </div>
          </div>
          {fallbackLoading ? (
            <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4">{Array.from({ length: 8 }).map((_, i) => <Skeleton key={i} className="h-80" />)}</div>
          ) : (fallback?.items.length ?? 0) > 0 ? (
            <><h3 className="mb-5 font-serif text-2xl font-semibold text-ink">{t("search.fallbackTitle")}</h3><div className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4">{fallback!.items.map((p) => <ProductCard key={p.id} p={p} searchQuery={q} />)}</div></>
          ) : null}
        </div>
      ) : (
        <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4">
          {data.items.map((p) => <ProductCard key={p.id} p={p} searchQuery={q} />)}
        </div>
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
  const [msg, setMsg] = useState("");
  const [busy, setBusy] = useState(false);
  const sess = useSession();

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setMsg("");
    try {
      // 成功后令牌由 shopApi 存进会话，心愿单/写评价随即可用
      if (tab === "login") await shopApi.login({ email, password });
      else await shopApi.register({ email, password, tenant_name: email.split("@")[0] });
      setMsg("✓ " + t(`account.${tab}`));
    } catch (err) {
      setMsg((err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  if (sess.isLoggedIn) {
    return (
      <Container className="py-10">
        <div className="mx-auto max-w-md card-surface p-7 text-center">
          <p className="text-ink">{sess.email || t("account.login")}</p>
          <button className="btn-primary mt-4 w-full" onClick={sess.logout}>
            {t("account.logout")}
          </button>
          <p className="mt-4 text-xs text-ink-faint">
            <Link to="/orders" className="link-cobalt">{t("account.orders")}</Link>
            {" · "}
            <Link to="/wishlist" className="link-cobalt">{t("wishlist.title")}</Link>
            {" · "}
            <Link to="/shop" className="link-cobalt">{t("nav.shop")}</Link>
          </p>
        </div>
      </Container>
    );
  }

  return (
    <Container className="py-10">
      <div className="mx-auto max-w-md card-surface p-7">
        <div className="mb-5 flex gap-2">
          {(["login", "register"] as const).map((x) => (
            <button type="button" key={x} onClick={() => { setTab(x); setMsg(""); }} className={cn("chip", tab === x && "bg-cobalt-600 text-white border-cobalt-600")}>
              {t(`account.${x}`)}
            </button>
          ))}
        </div>
        <form onSubmit={submit} className="flex flex-col gap-3">
          <input className="input" required type="email" placeholder={t("account.email")} value={email} onChange={(e) => setEmail(e.target.value)} />
          <input className="input" required type="password" placeholder={t("account.password")} value={password} onChange={(e) => setPassword(e.target.value)} />
          <button className="btn-primary w-full" disabled={busy}>{t(`account.${tab}`)}</button>
        </form>
        {msg && <p className={cn("mt-3 text-sm", msg.startsWith("✓") ? "text-jade" : "text-err")} role="alert">{msg}</p>}
        <p className="mt-4 text-center text-xs text-ink-faint">{t("account.guest")} · <Link to="/shop" className="link-cobalt">{t("nav.shop")}</Link></p>
      </div>
    </Container>
  );
}

function OrderCard({ order }: { order: OrderSummary }) {
  const { t } = useI18n();
  return (
    <article className="card-surface p-4">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <strong className="text-ink">#{order.order_no}</strong>
        <span className="chip text-xs">{order.status}</span>
      </div>
      <p className="mt-2 text-sm text-ink-dim">{money(order.total_cents, order.currency)}</p>
      {order.items?.length ? (
        <ul className="mt-3 space-y-1 text-sm text-ink-dim">
          {order.items.map((item, index) => <li key={`${item.product_name}-${index}`}>{item.product_name} × {item.qty}</li>)}
        </ul>
      ) : null}
      <div className="mt-4 flex flex-wrap gap-3 text-sm">
        <Link to="/contact" className="link-cobalt">{t("nav.contact")}</Link>
        <Link to="/policy/returns" className="link-cobalt">{t("policy.returns")}</Link>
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
      <h1 className="font-serif text-3xl text-ink">{t("account.orders")}</h1>
      {isLoggedIn ? (
        <section className="mt-6 space-y-3">
          {memberOrders.isLoading ? <Spinner /> : (memberOrders.data?.orders ?? []).length ? (
            memberOrders.data!.orders.map((row) => <OrderCard key={row.id} order={row} />)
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
                    <button key={row.order_no} type="button" className={cn("chip", selected === index && "bg-cobalt-600 text-white border-cobalt-600")}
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
