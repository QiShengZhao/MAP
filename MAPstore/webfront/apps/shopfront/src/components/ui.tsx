import { useState, useEffect, useRef, type ReactNode } from "react";
import { SmartLink } from "@/router/SmartLink";
import { cn } from "@/lib/cn";
import { money, discountPct } from "@/lib/format";
import { trackShopEvent } from "@/lib/analytics";
import { useI18n } from "@/i18n";
import { useCart } from "@/state/cart";
import { useUI } from "@/state/ui";
import { usePrefersReducedMotion } from "./experience/Reveal";
import type { Category, Product } from "@/api/types";

export function Container({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={cn("shop-container", className)}>{children}</div>;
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
            <h2 className="font-serif text-3xl font-semibold text-ink sm:text-4xl">{title}</h2>
            {sub && <p className="mt-2 max-w-2xl text-ink-dim">{sub}</p>}
          </div>
          <div className="shrink-0">{action}</div>
        </div>
      ) : (
        <>
          {eyebrow && <div className="eyebrow mb-2">{eyebrow}</div>}
          <h2 className="font-serif text-3xl font-semibold text-ink sm:text-4xl">{title}</h2>
          {sub && <p className="mt-2 max-w-2xl text-ink-dim">{sub}</p>}
        </>
      )}
    </div>
  );
}

// 统一图片组件：预留宽高比防止布局抖动(CLS)，默认懒加载 + 异步解码，
// 首屏 LCP 图可传 priority 提升为 fetchpriority=high；加载中骨架、加载失败优雅降级为青花瓷占位。
export function Img({
  src,
  alt,
  ratio,
  priority,
  className,
}: {
  src?: string;
  alt: string;
  ratio?: string;
  priority?: boolean;
  className?: string;
}) {
  const [loaded, setLoaded] = useState(false);
  const [errored, setErrored] = useState(false);

  if (!src || errored) {
    return (
      <div className={cn("flex items-center justify-center bg-gradient-to-br from-cobalt-50 to-cobalt-100", className)}>
        <span className="font-serif text-4xl text-cobalt-300">{alt.slice(0, 1) || "M"}</span>
      </div>
    );
  }

  return (
    <div
      className={cn("relative overflow-hidden bg-cobalt-50", className)}
      style={ratio ? { aspectRatio: ratio } : undefined}
    >
      {!loaded && <div className="absolute inset-0 animate-pulse bg-cobalt-50" />}
      <img
        src={src}
        alt={alt}
        loading={priority ? "eager" : "lazy"}
        decoding="async"
        onLoad={() => setLoaded(true)}
        onError={() => setErrored(true)}
        className={cn("h-full w-full object-cover transition-opacity duration-500", loaded ? "opacity-100" : "opacity-0")}
      />
    </div>
  );
}

function ProductImage({ p, className }: { p: Product; className?: string }) {
  return <Img src={p.image_url} alt={p.name} className={cn("h-full w-full", className)} />;
}

export function ProductCard({ p, searchQuery, shop }: { p: Product; searchQuery?: string; shop?: string }) {
  const { t } = useI18n();
  const { add } = useCart();
  const { openCart } = useUI();
  const off = discountPct(p.price_cents, p.compare_at_price_cents);
  const rating = p.rating?.average ?? 0;
  const slug = p.slug || p.id;
  const productUrl = `/product/${slug}${shop ? `?shop=${encodeURIComponent(shop)}` : ""}`;
  const lowStock = p.in_stock && p.stock != null && p.stock <= 10;
  return (
    <SmartLink
      to={productUrl}
      onClick={() => {
        if (searchQuery) {
          trackShopEvent("search_click", { query: searchQuery, product_id: p.id });
        }
      }}
      className="group card-surface flex flex-col overflow-hidden transition-all duration-300 hover:-translate-y-1 hover:shadow-lift"
    >
      <div className="relative aspect-[4/5] overflow-hidden">
        <ProductImage p={p} className="transition-transform duration-500 group-hover:scale-105" />
        <div className="absolute left-3 top-3 flex flex-col gap-1.5">
          {off && <span className="chip bg-cobalt-600 text-white border-cobalt-600">-{off}%</span>}
          {lowStock && <span className="chip border-jade/20 bg-jade/10 text-jade">{t("common.lowStock", { n: p.stock })}</span>}
          {p.badges?.map((b) => (
            <span key={b} className="chip">
              {b}
            </span>
          ))}
          {!p.in_stock && <span className="chip bg-ink/80 text-white border-ink/80">{t("common.outOfStock")}</span>}
        </div>
        {p.in_stock && !(p.variants?.length) && (
          <button
            type="button"
            aria-label={t("product.addToCart")}
            onClick={(e) => {
              e.preventDefault();
              e.stopPropagation();
              add(p, 1, undefined, shop);
              openCart();
            }}
            className="absolute bottom-3 right-3 z-10 flex h-10 w-10 items-center justify-center rounded-full bg-cobalt-600 text-white shadow-lift transition-all duration-300 hover:bg-cobalt-700 opacity-0 translate-y-2 group-hover:opacity-100 group-hover:translate-y-0 focus-visible:opacity-100"
          >
            <svg viewBox="0 0 24 24" className="h-5 w-5" fill="none" stroke="currentColor" strokeWidth="2">
              <path d="M6 6h15l-1.5 9h-12z" strokeLinejoin="round" />
              <circle cx="9" cy="20" r="1.4" />
              <circle cx="18" cy="20" r="1.4" />
              <path d="M6 6L5 3H2" strokeLinecap="round" />
            </svg>
          </button>
        )}
      </div>
      <div className="flex flex-1 flex-col p-4">
        {rating > 0 && (
          <div className="mb-1 flex items-center gap-1 text-xs text-cobalt-600">
            <RatingStars value={rating} />
            <span className="text-ink-faint">({p.rating?.count ?? 0})</span>
          </div>
        )}
        <h3 className="line-clamp-2 font-medium text-ink group-hover:text-cobalt-700">{p.name}</h3>
        <div className="mt-auto flex items-end justify-between pt-3">
          <PriceTag cents={p.price_cents} compare={p.compare_at_price_cents} currency={p.currency} from={p.price_from} taxMode={p.display_mode} taxRateBps={p.tax_rate_bps} taxCollected={p.tax_collected} />
        </div>
      </div>
    </SmartLink>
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
  const big = size === "lg" ? "text-2xl" : size === "sm" ? "text-sm" : "text-lg";
  return (
    <div className="flex flex-col gap-0.5">
      <div className="flex items-baseline gap-2">
        {from && <span className="text-xs text-ink-faint">{from} </span>}
        <span className={cn("font-semibold text-cobalt-700", big)}>{money(cents, currency)}</span>
        {compare && compare > cents && <span className="text-sm text-ink-faint line-through">{money(compare, currency)}</span>}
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
  const full = Math.round(value);
  return (
    <span className="inline-flex" aria-label={`${value} / 5`}>
      {[1, 2, 3, 4, 5].map((i) => (
        <svg key={i} viewBox="0 0 20 20" className={cn("h-3.5 w-3.5", i <= full ? "fill-cobalt-500" : "fill-cobalt-100")}>
          <path d="M10 1.5l2.6 5.3 5.9.9-4.3 4.1 1 5.8L10 15l-5.2 2.7 1-5.8L1.5 7.7l5.9-.9z" />
        </svg>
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
      className="group card-surface flex flex-col items-center gap-3 p-5 text-center transition-all duration-300 hover:-translate-y-1 hover:shadow-lift"
    >
      <div className="flex h-16 w-16 items-center justify-center overflow-hidden rounded-full bg-cobalt-50 text-3xl transition-colors group-hover:bg-cobalt-100">
        {c.image_url ? <Img src={c.image_url} alt={c.name} className="h-full w-full" /> : categoryIcon(c)}
      </div>
      <span className="font-medium text-ink group-hover:text-cobalt-700">{c.name}</span>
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
    <div className="flex items-center gap-1.5 font-mono text-sm tabular-nums text-cobalt-700">
      {[h, m, s].map((v, i) => (
        <span key={i} className="rounded-md bg-cobalt-600 px-2 py-1 text-white">
          {pad(v)}
        </span>
      ))}
    </div>
  );
}

export function Skeleton({ className }: { className?: string }) {
  return <div className={cn("animate-pulse rounded-xl bg-cobalt-50", className)} />;
}

export function EmptyState({ title, hint, children }: { title: string; hint?: string; children?: ReactNode }) {
  return (
    <div className="card-surface flex flex-col items-center gap-2 px-6 py-14 text-center">
      <div className="porcelain-divider mb-2 w-24" />
      <p className="font-serif text-lg text-ink">{title}</p>
      {hint && <p className="text-sm text-ink-dim">{hint}</p>}
      {children}
    </div>
  );
}

export function PorcelainDivider() {
  return (
    <div className="relative my-2">
      <div className="porcelain-divider" />
    </div>
  );
}

export function Spinner({ className }: { className?: string }) {
  return <div className={cn("h-5 w-5 animate-spin rounded-full border-2 border-cobalt-200 border-t-cobalt-600", className)} />;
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

  const text = decimals > 0 ? val.toFixed(decimals) : Math.round(val).toLocaleString();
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
      <SmartLink to="/" className="hover:text-cobalt-700">
        {t("nav.home")}
      </SmartLink>
      {items.map((it, i) => (
        <span key={i} className="flex items-center gap-1.5">
          <span>/</span>
          {it.to ? <SmartLink to={it.to} className="hover:text-cobalt-700">{it.label}</SmartLink> : <span className="text-ink-dim">{it.label}</span>}
        </span>
      ))}
    </nav>
  );
}
