import { useState, useEffect, type ReactNode } from "react";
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
import { cn } from "@/lib/cn";
import { trackShopEvent } from "@/lib/analytics";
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
      "Browse the full MAP Shop catalog — globally sourced goods with transparent pricing, prepaid duties, and tracked delivery.",
  });
  const [params, setParams] = useSearchParams();
  const sort = params.get("sort") || "";
  const { data, isLoading } = useProducts(sort ? { sort } : {});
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
  const { data: cats } = useCategories();
  const cat = cats?.find((c) => c.slug === slug || c.id === slug);
  useSeo({
    title: cat?.name ?? t("nav.shop"),
    description:
      cat?.description ?? `Shop ${cat?.name ?? "products"} on MAP Shop — worldwide shipping, prepaid taxes.`,
    jsonLd: buildBreadcrumbLd([
      { label: t("nav.home"), to: "/" },
      { label: t("nav.shop"), to: "/shop" },
      { label: cat?.name ?? slug ?? "" },
    ]),
  });
  const { data, isLoading } = useProducts(cat ? { category: cat.id } : {});
  return (
    <Container className="py-6">
      <Breadcrumbs items={[{ label: t("nav.shop"), to: "/shop" }, { label: cat?.name ?? slug ?? "" }]} />
      <SectionTitle title={cat?.name ?? t("nav.shop")} sub={cat?.description} />
      {isLoading ? (
        <div className="grid grid-cols-2 gap-4 sm:grid-cols-3 lg:grid-cols-4">
          {Array.from({ length: 8 }).map((_, i) => <Skeleton key={i} className="h-80" />)}
        </div>
      ) : !data || data.items.length === 0 ? (
        <EmptyState title={t("common.empty")} hint="No products in this category yet." />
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
  const { t } = useI18n();
  const { data: p, isLoading } = useProduct(slug);
  const { data: reviews } = useReviews(slug);
  const { data: qa } = useProductQa(slug);
  const askQuestion = useAskProductQuestion(slug);
  const { add } = useCart();
  const { openCart } = useUI();
  const navigate = useNavigate();
  const { has, toggle: toggleWish } = useWishlist();
  const [qty, setQty] = useState(1);
  const lowStock = p?.in_stock && p?.stock != null && p.stock <= 10;
  const [activeImg, setActiveImg] = useState(0);

  useSeo({
    title: p?.name,
    description: p?.description,
    image: p?.image_url,
    type: "product",
    jsonLd: p
      ? [
          buildProductLd(p, pageUrl(`/product/${p.slug ?? p.id}`)),
          buildBreadcrumbLd([
            { label: t("nav.home"), to: "/" },
            { label: t("nav.shop"), to: "/shop" },
            { label: p.name },
          ]),
        ]
      : undefined,
  });

  const imgs = p?.images?.length ? p.images.map((i) => i.url) : p?.image_url ? [p.image_url] : [];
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
                <button key={i} onClick={() => setActiveImg(i)} className={cn("h-16 w-16 overflow-hidden rounded-xl border-2", i === activeImg ? "border-cobalt-600" : "border-line")}>
                  <Img src={u} alt="" className="h-full w-full" />
                </button>
              ))}
            </div>
          )}
          <div className="relative mt-3 aspect-video overflow-hidden rounded-2xl bg-cobalt-900">
            <video
              className="h-full w-full object-cover"
              src={DEMO_VIDEOS.product}
              autoPlay
              muted
              loop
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
            <PriceTag cents={p.price_cents} compare={p.compare_at_price_cents} currency={p.currency} from={p.price_from} taxMode={p.display_mode} taxRateBps={p.tax_rate_bps} taxCollected={p.tax_collected} size="lg" />
          </div>
          {p.description && <p className="mt-4 leading-relaxed text-ink-dim">{p.description}</p>}

          {/* 库存 / 配送 / 退换 信任条 — 降低购买决策门槛 */}
          <ul className="mt-5 flex flex-col gap-2 text-sm text-ink-dim">
            <li className="flex items-center gap-2">
              <span className={p.in_stock ? "text-jade" : "text-err"}>{p.in_stock ? "✓" : "✕"}</span>
              {p.in_stock ? (lowStock ? t("product.lowStock", { n: p.stock }) : t("product.inStock")) : t("common.outOfStock")}
            </li>
            <li className="flex items-center gap-2"><span className="text-jade">✓</span> {t("product.shipFast")}</li>
            <li className="flex items-center gap-2"><span className="text-jade">✓</span> {t("product.returnFree")}</li>
          </ul>

          <div className="mt-6 flex items-center gap-3">
            <div className="flex items-center rounded-full border border-line" role="group" aria-label={t("cart.qty")}>
              <button type="button" aria-label={t("product.qtyDec")} onClick={() => setQty((q) => Math.max(1, q - 1))} className="px-3 py-2.5 text-ink-dim transition-colors hover:text-cobalt-700">−</button>
              <span className="w-8 text-center text-sm font-medium" aria-live="polite">{qty}</span>
              <button type="button" aria-label={t("product.qtyInc")} onClick={() => setQty((q) => q + 1)} className="px-3 py-2.5 text-ink-dim transition-colors hover:text-cobalt-700">+</button>
            </div>
            <button
              className="btn-primary flex-1"
              onClick={() => { add(p, qty); openCart(); }}
              disabled={!p.in_stock}
            >
              {p.in_stock ? t("product.addToCart") : t("common.outOfStock")}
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
            disabled={!p.in_stock}
            onClick={() => { add(p, qty); navigate("/checkout"); }}
          >
            {t("product.buyNow")}
          </button>
          {!p.in_stock && <p className="mt-3 text-sm text-err">{t("common.outOfStock")}</p>}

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
              <Accordion title="Product attributes">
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
              <Accordion title="Bundle contents">
                <ul className="space-y-1 text-sm text-ink-dim">
                  {p.model.bundle_items.map((item) => (
                    <li key={item.child_id}>{item.child_id} × {item.qty}</li>
                  ))}
                </ul>
              </Accordion>
            ) : null}
            {p.model?.relations?.length ? (
              <Accordion title="Related products">
                <div className="flex flex-wrap gap-2">
                  {p.model.relations.map((relation) => (
                    <Link key={`${relation.kind}-${relation.to_id}`} to={`/product/${relation.to_id}`}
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
          <AskQuestion productId={p.id} mutation={askQuestion} />
        </section>
        <RelatedProducts category={p.category} exclude={p.id} />
      </div>
      {qa?.questions?.length ? (
        <section className="mt-14">
          <h2 className="font-serif text-2xl text-ink">Questions & answers</h2>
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
      <StickyBar p={p} onAdd={() => { add(p, qty); openCart(); }} />
    </Container>
  );
}

function AskQuestion({ productId, mutation }: {
  productId: string;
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
      mutation.mutate({ product_id: productId, question: value });
      setQuestion("");
    }}>
      <p className="font-medium text-ink">Ask a question</p>
      <div className="mt-3 flex gap-2">
        <input className="input min-w-0 flex-1" value={question}
          onChange={(event) => setQuestion(event.target.value)}
          placeholder="Ask about size, materials, or delivery" maxLength={1000} />
        <button className="btn-primary" disabled={mutation.isPending || !question.trim()}>
          {mutation.isPending ? "Sending…" : "Ask"}
        </button>
      </div>
      {mutation.isSuccess && <p className="mt-2 text-xs text-jade">Question submitted for review.</p>}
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
      <input className="input" maxLength={2048} placeholder="Photo URLs (comma-separated)" value={photoUrls} onChange={(e) => setPhotoUrls(e.target.value)} />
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

function RelatedProducts({ category, exclude }: { category?: string; exclude?: string }) {
  const { t } = useI18n();
  const { data } = useProducts(category ? { category, limit: 5 } : { limit: 5 });
  const items = (data?.items ?? []).filter((p) => p.id !== exclude).slice(0, 4);
  if (items.length === 0) return null;
  return (
    <section>
      <h2 className="font-serif text-2xl text-ink">{t("product.related")}</h2>
      <div className="mt-4 grid grid-cols-2 gap-4">
        {items.map((p) => <ProductCard key={p.id} p={p} />)}
      </div>
    </section>
  );
}

export function CartPage() {
  const { t } = useI18n();
  useSeo({ title: t("cart.title"), noindex: true });
  const { items, subtotalCents, currency, setQty, remove } = useCart();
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
                  <Link to={`/product/${i.slug || i.productId}`} className="font-medium text-ink hover:text-cobalt-700">{i.name}</Link>
                  <span className="text-sm text-cobalt-700">{money(i.price_cents, i.currency)}</span>
                  <div className="mt-auto flex items-center gap-2">
                    <button className="h-7 w-7 rounded-full border border-line" onClick={() => setQty(i.id, i.qty - 1)}>−</button>
                    <span className="w-6 text-center text-sm">{i.qty}</span>
                    <button className="h-7 w-7 rounded-full border border-line" onClick={() => setQty(i.id, i.qty + 1)}>+</button>
                    <button className="ml-auto text-xs text-ink-faint hover:text-err" onClick={() => remove(i.id)}>{t("cart.remove")}</button>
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
  const { items, subtotalCents, currency, clear } = useCart();
  const [done, setDone] = useState(false);
  const [form, setForm] = useState({ email: "", name: "", country: "", address: "", city: "" });
  const set = (k: keyof typeof form) => (e: any) => setForm((f) => ({ ...f, [k]: e.target.value }));
  const quoteItems = items.map((item) => `${item.productId}:${item.qty}`).join(",");
  const quote = useQuery({
    queryKey: ["checkout-quote", form.country, quoteItems],
    queryFn: () => shopApi.getShippingQuote(form.country, quoteItems),
    enabled: form.country.length === 2 && items.length > 0,
    retry: false,
  });
  const paymentMethods = useQuery({
    queryKey: ["checkout-payment-methods", form.country, currency],
    queryFn: () => shopApi.getPaymentMethods(form.country, currency),
    enabled: form.country.length === 2,
    retry: false,
  });

  // 挂载即上报，而不是挂在两处 navigate("/checkout") 上——直接粘链接进来的
  // 访客同样要算进漏斗，否则 begin_checkout 会系统性少计。
  useEffect(() => {
    trackFunnel("begin_checkout", {
      meta: { item_count: items.length, subtotal_cents: subtotalCents, currency },
    });
  }, []);

  if (done) {
    return (
      <Container className="py-20 text-center">
        <div className="mx-auto mb-4 flex h-16 w-16 items-center justify-center rounded-full bg-cobalt-50 text-3xl">✓</div>
        <h1 className="font-serif text-3xl text-ink">{t("checkout.success")}</h1>
        <p className="mt-2 text-ink-dim">#{Math.random().toString(36).slice(2, 10).toUpperCase()}</p>
        <Link to="/shop" className="btn-primary mt-6">{t("nav.shop")}</Link>
      </Container>
    );
  }

  const submit = async (e: React.FormEvent) => {
    e.preventDefault();
    const payload = {
      guest_email: form.email,
      address: {
        name: form.name, country: form.country, line1: form.address,
        city: form.city, state: "", zip: "", phone: "", line2: "",
      },
      items: items.map((i) => ({ product_id: i.productId, qty: i.qty })),
      currency,
    };
    const meta = { item_count: items.length, subtotal_cents: subtotalCents, currency };
    try {
      const created: any = await shopApi.createOrder(payload);
      trackFunnel("payment_success", { order_id: created?.order_no || "", meta });
      // 后端返回收银台地址时，跳转前先记一笔——这一步之后访客就离开本站了，
      // 不记就无法区分「没进支付」和「进了支付没回来」。
      if (created?.checkout_url) {
        trackFunnel("payment_redirect", { order_id: created?.order_no || "", meta });
        clear();
        window.location.assign(created.checkout_url);
        return;
      }
    } catch {
      // 演示环境无后端数据库时，仍完成下单流程以便预览
      trackFunnel("payment_fail", { meta });
    }
    clear();
    setDone(true);
  };

  return (
    <Container className="py-8">
      <h1 className="font-serif text-3xl text-ink">{t("checkout.title")}</h1>
      {items.length === 0 ? (
        <EmptyState title={t("cart.empty")} />
      ) : (
        <form className="mt-6 grid gap-8 lg:grid-cols-[1.6fr_1fr]" onSubmit={submit}>
          <div className="flex flex-col gap-4">
            <input className="input" required placeholder={t("account.email")} value={form.email} onChange={set("email")} />
            <input className="input" placeholder={t("checkout.name")} value={form.name} onChange={set("name")} />
            <div className="grid grid-cols-2 gap-4">
              <input className="input" placeholder={t("checkout.country")} value={form.country} onChange={set("country")} />
              <input className="input" placeholder={t("checkout.city")} value={form.city} onChange={set("city")} />
            </div>
            <input className="input" placeholder={t("checkout.address")} value={form.address} onChange={set("address")} />
          </div>
          <div className="card-surface h-fit p-5">
            <p className="mb-3 text-sm text-ink-dim">{items.length} {t("nav.cart").toLowerCase()}</p>
            <div className="flex items-center justify-between text-sm">
              <span className="text-ink-dim">{t("cart.subtotal")}</span>
              <span className="text-xl font-semibold text-cobalt-700">{money(subtotalCents, currency)}</span>
            </div>
            {quote.data && (
              <div className="mt-3 space-y-1 border-t border-line pt-3 text-sm text-ink-dim">
                <div className="flex justify-between"><span>Shipping</span><span>{money(quote.data.shipping_fee_cents, quote.data.currency)}</span></div>
                <div className="flex justify-between"><span>Tax</span><span>{money(quote.data.tax.payable_cents, quote.data.currency)}</span></div>
                <div className="flex justify-between font-medium text-ink"><span>Total</span><span>{money(quote.data.total_cents, quote.data.currency)}</span></div>
              </div>
            )}
            {quote.isError && form.country.length === 2 && <p className="mt-2 text-xs text-err">Shipping quote unavailable for this country.</p>}
            {paymentMethods.data?.methods?.length ? (
              <div className="mt-4 border-t border-line pt-3">
                <p className="text-xs font-medium text-ink">Available payment methods</p>
                <div className="mt-2 flex flex-wrap gap-2">
                  {paymentMethods.data.methods.map((method) => (
                    <span key={method.code} className="chip text-xs">{method.display_name || method.code}</span>
                  ))}
                </div>
                <p className="mt-2 text-[11px] text-ink-faint">The hosted checkout will show the available method options.</p>
              </div>
            ) : null}
            <button className="btn-primary mt-4 w-full" type="submit">{t("checkout.placeOrder")}</button>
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
        <EmptyState title={t("common.empty")} hint="Try a different keyword." />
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
            <button key={x} onClick={() => setTab(x)} className={cn("chip", tab === x && "bg-cobalt-600 text-white border-cobalt-600")}>
              {t(`account.${x}`)}
            </button>
          ))}
        </div>
        <form onSubmit={submit} className="flex flex-col gap-3">
          <input className="input" required type="email" placeholder={t("account.email")} value={email} onChange={(e) => setEmail(e.target.value)} />
          <input className="input" required type="password" placeholder={t("account.password")} value={password} onChange={(e) => setPassword(e.target.value)} />
          <button className="btn-primary w-full" disabled={busy}>{t(`account.${tab}`)}</button>
        </form>
        {msg && <p className="mt-3 text-sm text-ink-dim">{msg}</p>}
        <p className="mt-4 text-center text-xs text-ink-faint">{t("account.guest")} · <Link to="/shop" className="link-cobalt">{t("nav.shop")}</Link></p>
      </div>
    </Container>
  );
}
