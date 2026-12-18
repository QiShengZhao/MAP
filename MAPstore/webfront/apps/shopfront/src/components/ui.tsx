import { useState, useEffect, useRef, type ReactNode } from "react";
import { isStoreProduct } from "@/lib/product-seller";
import { SmartLink } from "@/router/SmartLink";
import { cn } from "@/lib/cn";
import { money, discountPct } from "@/lib/format";
import { trackShopEvent } from "@/lib/analytics";
import { useI18n } from "@/i18n";
import { useCart } from "@/state/cart";
import { useUI } from "@/state/ui";
import { usePrefersReducedMotion } from "./experience/Reveal";
import type { Category, Product } from "@/api/types";
import { StatusPanel } from "@shop/shared";
import { Check, ImageOff, ShoppingCart, SlidersHorizontal, Star } from "lucide-react";
import "@/styles/product-card.css";

export function Container({ children, className, ...attributes }: React.HTMLAttributes<HTMLDivElement>) {
  return <div {...attributes} className={cn("shop-container", className)}>{children}</div>;
}

export function SectionTitle({
  eyebrow,
  title,
  sub,
  center,
  action,
}: {
  eyebrow?: string;
  title: string;
  sub?: string;
  center?: boolean;
  action?: ReactNode;
}) {
  return (
    <div className={cn("mb-8 flex flex-col gap-3", center && "items-center text-center")}>
      {action ? (
        <div className="flex w-full items-end justify-between gap-4">
          <div className={cn(center && "mx-auto text-center")}>
            {eyebrow && <div className="eyebrow mb-2">{eyebrow}</div>}
            <h2 className="font-sans text-3xl font-semibold text-ink sm:text-4xl">{title}</h2>
            {sub && <p className="mt-2 max-w-2xl text-ink-dim">{sub}</p>}
          </div>
          <div className="shrink-0">{action}</div>
        </div>
      ) : (
        <>
          {eyebrow && <div className="eyebrow mb-2">{eyebrow}</div>}
          <h2 className="font-sans text-3xl font-semibold text-ink sm:text-4xl">{title}</h2>
          {sub && <p className="mt-2 max-w-2xl text-ink-dim">{sub}</p>}
        </>
      )}
    </div>
  );
}

// 统一图片组件：预留宽高比防止布局抖动(CLS)，默认懒加载 + 异步解码，
// 首屏 LCP 图可传 priority 提升为 fetchpriority=high；加载中骨架、加载失败优雅降级为商城占位。
type ImgProps = {
  src?: string;
  alt: string;
  fallback?: "product" | "card";
  ratio?: string;
  priority?: boolean;
  srcSet?: string;
  sizes?: string;
  className?: string;
  width?: number;
  height?: number;
};

// Reset state synchronously on a new source. A cached image can finish before
// passive effects run, so an effect that resets loaded may hide it forever.
export function Img(props: ImgProps) {
  return <ImageSource key={props.src} {...props} />;
}

function ImageSource({
  src,
  alt,
  fallback,
  ratio,
  priority,
  srcSet,
  sizes,
  className,
  width = 1600,
  height = 1000,
}: ImgProps) {
  const { t } = useI18n();
  const [loaded, setLoaded] = useState(false);
  const [errored, setErrored] = useState(false);
  const [fallbackVisualFailed, setFallbackVisualFailed] = useState(false);
  const [fallbackVisualLoaded, setFallbackVisualLoaded] = useState(false);

  if (!src || errored) {
    const unavailable = t(src ? "product.imageError" : "product.imageUnavailable");
    const accessibleLabel = alt ? `${alt}. ${unavailable}` : unavailable;
    if (fallback === "card") {
      return (
        <div className={cn("product-card-placeholder", className)} role="img" aria-label={accessibleLabel}
          data-image-placeholder="true" data-image-state={src ? "error" : "missing"}>
          <ImageOff size={28} strokeWidth={1.5} aria-hidden="true" />
          <span>{unavailable}</span>
        </div>
      );
    }
    if (fallback === "product" && !fallbackVisualFailed) {
      const base = `${import.meta.env.BASE_URL}images/marketplace/product-image-unavailable-v1`;
      return (
        <figure role="img" aria-label={accessibleLabel} data-image-placeholder="true" data-image-fallback-visual="true" data-image-asset-kind="generated-neutral-product-fallback" data-image-asset-state={fallbackVisualLoaded ? "loaded" : "loading"} data-image-state={src ? "error" : "missing"} style={ratio ? { aspectRatio: ratio } : undefined} className={cn("image-empty-state flex flex-col items-center justify-center gap-3 bg-action-50", className)}>
          <picture className="image-empty-art" aria-hidden="true" data-image-asset-media="responsive">
            <source type="image/avif" srcSet={`${base}-320.avif 320w, ${base}-640.avif 640w, ${base}-960.avif 960w`} sizes="(max-width: 639px) 100vw, 640px" />
            <img src={`${base}.png`} alt="" width={1254} height={1254} decoding="async" onLoad={() => setFallbackVisualLoaded(true)} onError={() => setFallbackVisualFailed(true)} />
          </picture>
          <span aria-hidden="true" className="image-empty-label">{unavailable}</span>
          <figcaption className="sr-only">{accessibleLabel}</figcaption>
        </figure>
      );
    }
    return (
      <figure role="img" aria-label={accessibleLabel} data-image-placeholder="true" data-image-fallback-visual="failed" data-image-asset-kind="text-only-product-fallback" data-image-asset-state="failed" data-image-state={src ? "error" : "missing"} style={ratio ? { aspectRatio: ratio } : undefined} className={cn("image-empty-state flex flex-col items-center justify-center gap-3 bg-action-50", className)}>
        <span aria-hidden="true" className="image-empty-monogram font-sans text-4xl text-action-300">{alt.slice(0, 1) || "M"}</span>
        <span aria-hidden="true" className="image-empty-label">{unavailable}</span>
        <figcaption className="sr-only">{accessibleLabel}</figcaption>
      </figure>
    );
  }

  return (
    <div
      data-image-state={loaded ? "loaded" : "loading"}
      className={cn("relative overflow-hidden bg-action-50", className)}
      style={ratio ? { aspectRatio: ratio } : undefined}
    >
      {!loaded && <div className="absolute inset-0 animate-pulse bg-action-50" />}
      <img
        src={src}
        alt={alt}
        width={width}
        height={height}
        srcSet={srcSet}
        sizes={sizes}
        loading={priority ? "eager" : "lazy"}
        {...(priority ? { fetchpriority: "high" as const } : {})}
        decoding="async"
        onLoad={() => setLoaded(true)}
        onError={() => setErrored(true)}
        className={cn("h-full w-full object-contain transition-opacity duration-500", loaded ? "opacity-100" : "opacity-0")}
      />
    </div>
  );
}

function QuickAdd({ p }: { p: Product }) {
  const { t } = useI18n();
  const name = p.name?.trim();
  const { add } = useCart();
  const { openCart } = useUI();
  const [added, setAdded] = useState(false);
  useEffect(() => {
    if (!added) return;
    const timer = window.setTimeout(() => setAdded(false), 2000);
    return () => window.clearTimeout(timer);
  }, [added]);
  return (
    <>
      <button type="button" className="product-card-action" data-added={added}
        aria-label={name ? t("product.addProductToCart", { name }) : t("common.addToCart")} aria-controls="cart-drawer"
        onClick={() => {
          setAdded(add(p, 1));
          // The drawer also explains rejected additions, e.g. incompatible subscriptions.
          openCart();
        }}>
        {added ? <Check size={20} aria-hidden="true" /> : <ShoppingCart size={19} aria-hidden="true" />}
      </button>
      <span className="sr-only" role="status">{added && name && t("product.addedToCart", { name })}</span>
    </>
  );
}

function PreviewLabel({ children, className }: { children: ReactNode; className?: string }) {
  return <span className={className}>{children}</span>;
}

export function ProductCard({ p, searchQuery, shop, preview = false }: {
  p: Product; searchQuery?: string; shop?: string; preview?: boolean;
}) {
  const { t } = useI18n();
  const off = discountPct(p.price_cents, p.compare_at_price_cents);
  const rating = p.rating?.average ?? 0;
  const ratingCount = p.rating?.count ?? 0;
  const name = p.name?.trim() || t("product.details");
  // Only ERP's signed preview passes a shop binding. It cannot open a PDP or mutate the buyer cart.
  if (preview ? !shop || (p.seller && p.seller.store_slug !== shop) : !isStoreProduct(p, shop)) return null;
  const CardLink = preview ? PreviewLabel : SmartLink;
  const slug = p.slug || p.id;
  const productUrl = `/product/${encodeURIComponent(slug)}`;
  const lowStock = p.in_stock && p.stock != null && p.stock > 0 && p.stock <= 10;
  const needsOptions = p.has_variants || p.variants?.length || p.sale_policy?.custom_fields?.length;
  const trackProductClick = () => {
    if (searchQuery) trackShopEvent("search_click", { query: searchQuery, product_id: p.id });
  };
  return (
    <article dir="auto" className="marketplace-product-card card-surface">
      <CardLink to={productUrl} onClick={trackProductClick} className="product-card-media" aria-label={name}>
        <Img src={p.image_url || p.images?.[0]?.url} alt={name} fallback="card" width={640} height={640} className="h-full w-full" />
        <div className="product-card-badges">
          {!!off && <span className="product-card-discount">-{off}%</span>}
          {p.badges?.slice(0, off ? 1 : 2).map(b => <span key={b}>{b}</span>)}
        </div>
      </CardLink>
      <div className="product-card-body">
        <h3 dir="auto" className="line-clamp-2 min-w-0 break-words">
          <CardLink to={productUrl} onClick={trackProductClick}>{name}</CardLink>
        </h3>
        <div className="product-card-facts">
          {rating > 0 && ratingCount > 0 && rating <= 5 && (
            <span className="product-card-rating">
              <Star size={14} fill="currentColor" aria-hidden="true" />
              <span role="img" aria-label={t("product.ratingOutOfFive", { value: rating })}>{rating}</span> ({ratingCount})
            </span>
          )}
          {typeof p.in_stock === "boolean" && <span className={cn("product-card-stock", !p.in_stock && "sold-out", lowStock && "low-stock")}>
            {!p.in_stock ? t("common.outOfStock") : lowStock ? t("common.lowStock", { n: p.stock }) : t("product.cardAvailable")}
          </span>}
        </div>
        <div className="product-card-offer">
          <PriceTag cents={p.price_cents} compare={p.compare_at_price_cents} currency={p.currency} from={p.price_from} taxMode={p.display_mode} taxRateBps={p.tax_rate_bps} taxCollected={p.tax_collected} />
          {!preview && p.in_stock && (needsOptions
            ? <SmartLink to={productUrl} onClick={trackProductClick} className="product-card-action product-card-options"
                aria-label={`${t("product.options")} · ${name}`}><SlidersHorizontal size={19} aria-hidden="true" /></SmartLink>
            : <QuickAdd key={productUrl} p={p} />)}
        </div>
      </div>
    </article>
  );
}

export function PriceTag({
  cents,
  compare,
  currency,
  from,
  size = "md",
  taxMode,
  taxRateBps,
  taxCollected,
}: {
  cents: number;
  compare?: number;
  currency: string;
  from?: boolean;
  size?: "sm" | "md" | "lg";
  /** "gross" = 标价已含税（欧盟 B2C 法定要求标注）；"net" = 税另计 */
  taxMode?: "gross" | "net";
  taxRateBps?: number;
  /** false = 平台不代收（DDU），买家收货时另付承运商 */
  taxCollected?: boolean;
}) {
  const { t } = useI18n();
  const big = size === "lg" ? "text-2xl" : size === "sm" ? "text-sm" : "text-lg";
  return (
    <div className="flex min-w-0 flex-col gap-0.5">
      <div className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
        {from && <span className="text-xs text-ink-faint">{t("common.from")} </span>}
        <span className={cn("font-semibold text-action-700", big)}>{money(cents, currency)}</span>
        {compare != null && compare > cents && <span className="text-sm text-ink-faint line-through">{money(compare, currency)}</span>}
      </div>
      <TaxNote mode={taxMode} rateBps={taxRateBps} collected={taxCollected} />
    </div>
  );
}

/**
 * 价格旁的税费标注（B4-3）。
 *
 * 欧盟 B2C 的价格标示指令要求向消费者展示含税价**并说明它已含税**；美国习惯
 * 是标净价、结算时加税。两地的数字都对，但不写清楚是哪一种，买家就只能自己
 * 猜——猜错的那部分会在结算页变成弃单。
 *
 * 税率未知（未传目的国、或目的地没配税规）时**什么都不显示**：宁可不声称，
 * 也不要挂一个没人算过的比例上去。
 */
function TaxNote({
  mode,
  rateBps,
  collected,
}: {
  mode?: "gross" | "net";
  rateBps?: number;
  collected?: boolean;
}) {
  const { t } = useI18n();
  if (!mode || !rateBps) return null;
  const pct = (rateBps / 100).toFixed(rateBps % 100 === 0 ? 0 : 2);
  const label =
    mode === "gross"
      ? t("price.taxIncluded", { pct })
      : collected === false
        ? t("price.taxOnDelivery")
        : t("price.taxExcluded");
  return <span className="text-xs text-ink-faint">{label}</span>;
}

export function RatingStars({ value }: { value: number }) {
  const { t } = useI18n();
  const full = Math.round(value);
  return (
    <span className="inline-flex" role="img" aria-label={t("product.ratingOutOfFive", { value })}>
      {[1, 2, 3, 4, 5].map((i) => (
        <Star
          key={i}
          aria-hidden="true"
          className={cn("h-3.5 w-3.5", i <= full ? "fill-action-500 text-action-500" : "fill-action-100 text-action-100")}
        />
      ))}
    </span>
  );
}

const DEPARTMENT_ICONS: Record<string, string> = {
  electronics: "📱", computers: "💻", "home-kitchen": "🏠", fashion: "👟",
  "beauty-personal-care": "✨", "health-household": "🩺", "grocery-gourmet": "🛒",
  baby: "🍼", "toys-games": "🧩", "sports-outdoors": "🏕️", "pet-supplies": "🐾",
  automotive: "🚘", "tools-home-improvement": "🛠️", "office-products": "📎",
  books: "📚", "arts-crafts-sewing": "🎨", "industrial-scientific": "🔬",
  "musical-instruments": "🎵", "video-games": "🎮",
};

export function categoryIcon(category: Category): string {
  return category.icon || DEPARTMENT_ICONS[category.slug || ""] || "▪";
}

export function CategoryCard({ c }: { c: Category }) {
  const slug = c.slug || c.id;
  return (
    <SmartLink
      to={`/c/${slug}`}
      className="group card-surface flex flex-col items-center gap-3 p-5 text-center transition-all duration-300 hover:shadow-card"
    >
      <div className="flex h-16 w-16 items-center justify-center overflow-hidden rounded-full bg-action-50 text-3xl transition-colors group-hover:bg-action-100">
        {c.image_url ? <Img src={c.image_url} alt={c.name} className="h-full w-full" /> : categoryIcon(c)}
      </div>
      <span className="font-medium text-ink group-hover:text-action-700">{c.name}</span>
    </SmartLink>
  );
}

export function CountdownTimer({ to }: { to: number }) {
  const [now, setNow] = useState(Date.now());
  useEffect(() => {
    const id = setInterval(() => setNow(Date.now()), 1000);
    return () => clearInterval(id);
  }, []);
  const diff = Math.max(0, to - now);
  const h = Math.floor(diff / 3_600_000);
  const m = Math.floor((diff % 3_600_000) / 60_000);
  const s = Math.floor((diff % 60_000) / 1000);
  const pad = (n: number) => String(n).padStart(2, "0");
  return (
    <div className="flex items-center gap-1.5 font-mono text-sm tabular-nums text-action-700">
      {[h, m, s].map((v, i) => (
        <span key={i} className="rounded-md bg-action-600 px-2 py-1 text-white">
          {pad(v)}
        </span>
      ))}
    </div>
  );
}

export function Skeleton({ className }: { className?: string }) {
  return <div className={cn("animate-pulse rounded-xl bg-action-50", className)} aria-hidden="true" />;
}

export function EmptyState({ title, hint, children, headingLevel = "span" }: { title: string; hint?: string; children?: ReactNode; headingLevel?: "span" | "h1" | "h2" }) {
  const Heading = headingLevel;
  return (
    <div className="card-surface">
      <StatusPanel status="empty" title={<Heading className="font-sans text-lg text-ink">{title}</Heading>} description={hint ?? ""} action={children} />
    </div>
  );
}

export function SectionDivider() {
  return (
    <div className="relative my-2">
      <div className="surface-divider" />
    </div>
  );
}

export function Spinner({ className }: { className?: string }) {
  return <div className={cn("h-5 w-5 animate-spin rounded-full border-2 border-action-200 border-t-action-600", className)} />;
}

/**
 * 数字滚动（CountUp）：进入视口后从 from 缓动到 to。
 * 尊重 prefers-reduced-motion：直接显示终值，不做滚动动画。
 */
export function CountUp({
  to,
  from = 0,
  duration = 1400,
  decimals = 0,
  prefix = "",
  suffix = "",
  className,
}: {
  to: number;
  from?: number;
  duration?: number;
  decimals?: number;
  prefix?: string;
  suffix?: string;
  className?: string;
}) {
  const ref = useRef<HTMLSpanElement>(null);
  const reduced = usePrefersReducedMotion();
  const [inView, setInView] = useState(false);
  const [val, setVal] = useState(from);

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    const io = new IntersectionObserver(
      (es) => es.forEach((e) => { if (e.isIntersecting) { setInView(true); io.disconnect(); } }),
      { threshold: 0.4 },
    );
    io.observe(el);
    return () => io.disconnect();
  }, []);

  useEffect(() => {
    if (reduced) { setVal(to); return; }
    if (!inView) return;
    let raf = 0;
    const start = performance.now();
    const tick = (now: number) => {
      const p = Math.min(1, (now - start) / duration);
      const eased = 1 - Math.pow(1 - p, 3);
      setVal(from + (to - from) * eased);
      if (p < 1) raf = requestAnimationFrame(tick);
    };
    raf = requestAnimationFrame(tick);
    return () => cancelAnimationFrame(raf);
  }, [inView, to, from, duration, reduced]);

  const { lang } = useI18n();
  const text = val.toLocaleString(lang, { minimumFractionDigits: decimals, maximumFractionDigits: decimals });
  return (
    <span ref={ref} className={className}>
      {prefix}{text}{suffix}
    </span>
  );
}

export function Breadcrumbs({ items }: { items: { label: string; to?: string }[] }) {
  const { t } = useI18n();
  return (
    <nav className="flex flex-wrap items-center gap-1.5 py-4 text-xs text-ink-faint">
      <SmartLink to="/" className="hover:text-action-700">
        {t("nav.home")}
      </SmartLink>
      {items.map((it, i) => (
        <span key={i} className="flex items-center gap-1.5">
          <span>/</span>
          {it.to ? <SmartLink to={it.to} className="hover:text-action-700">{it.label}</SmartLink> : <span className="text-ink-dim">{it.label}</span>}
        </span>
      ))}
    </nav>
  );
}
