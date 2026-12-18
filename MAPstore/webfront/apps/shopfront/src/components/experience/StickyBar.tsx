import { useEffect, useState, type RefObject } from "react";
import { Img, PriceTag } from "@/components/ui";
import { useI18n } from "@/i18n";
import { cn } from "@/lib/cn";
import type { Product, ProductVariant } from "@/api/types";

/** Keep the same SKU, quantity and stock checks when the inline actions scroll away. */
export function StickyBar({ p, variant, anchor, quantity, inStock, onAdd }: {
  p: Product;
  variant?: ProductVariant;
  anchor: RefObject<HTMLElement>;
  quantity: number;
  inStock: boolean;
  onAdd: () => void;
}) {
  const { t } = useI18n();
  const [show, setShow] = useState(false);
  useEffect(() => {
    const actions = anchor.current;
    if (!actions) return;
    const header = document.querySelector(".shop-header");
    const update = () => setShow(actions.getBoundingClientRect().bottom <= (header?.getBoundingClientRect().bottom ?? 0));
    // Large scroll jumps can skip the entire inline button row. Also recheck
    // when destination estimates or translated labels change the layout.
    const observer = typeof ResizeObserver === "undefined" ? null : new ResizeObserver(update);
    observer?.observe(actions.closest(".marketplace-product-layout") ?? actions);
    if (header) observer?.observe(header);
    update();
    window.addEventListener("scroll", update, { passive: true });
    return () => {
      window.removeEventListener("scroll", update);
      observer?.disconnect();
    };
  }, [anchor, p.id]);

  return (
    <div
      data-pdp-sticky
      className={cn(
        "pdp-sticky fixed inset-x-0 bottom-0 z-40 border-t border-line bg-white shadow-[0_-8px_24px_rgba(20,30,50,0.08)] motion-safe:transition-transform [padding-bottom:env(safe-area-inset-bottom)]",
        show ? "translate-y-0" : "translate-y-full pointer-events-none",
      )}
      aria-hidden={!show}
    >
      <div className="mx-auto flex max-w-[1200px] items-center gap-3 px-4 py-3">
        <Img src={variant?.image_url || p.image_url} alt="" fallback="card" className="hidden h-12 w-12 shrink-0 rounded-xl sm:block" />
        <div className="min-w-0 flex-1">
          <p className="truncate text-sm font-medium text-ink">{p.name}{variant?.label && ` · ${variant.label}`}</p>
          <PriceTag cents={variant?.price_cents ?? p.price_cents} compare={p.compare_at_price_cents} currency={p.currency} from={!variant && p.price_from} taxMode={p.display_mode} taxRateBps={p.tax_rate_bps} taxCollected={p.tax_collected} />
        </div>
        <button type="button" className="btn-primary" disabled={!inStock} tabIndex={show ? 0 : -1} onClick={onAdd}>
          {inStock ? t("product.addToCart") : t("common.outOfStock")}
          {inStock && quantity > 1 && <span className="shrink-0">× {quantity}</span>}
        </button>
      </div>
    </div>
  );
}
