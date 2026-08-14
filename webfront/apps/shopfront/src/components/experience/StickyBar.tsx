import { useEffect, useState } from "react";
import { Img, PriceTag } from "@/components/ui";
import { useI18n } from "@/i18n";
import { cn } from "@/lib/cn";
import type { Product } from "@/api/types";

/** Sticky add-to-cart bar that appears after scrolling past the product hero. */
export function StickyBar({ p, onAdd }: { p: Product; onAdd: () => void }) {
  const { t } = useI18n();
  const [show, setShow] = useState(false);
  useEffect(() => {
    const onScroll = () => setShow(window.scrollY > 520);
    onScroll();
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => window.removeEventListener("scroll", onScroll);
  }, []);
  return (
    <div
      className={cn(
        "fixed inset-x-0 bottom-0 z-40 border-t border-line bg-white/95 shadow-[0_-8px_24px_rgba(20,30,50,0.08)] backdrop-blur transition-transform duration-300",
        show ? "translate-y-0" : "translate-y-full",
      )}
      aria-hidden={!show}
    >
      <div className="mx-auto flex max-w-[1200px] items-center gap-3 px-4 py-3">
        <Img src={p.image_url} alt={p.name} className="h-12 w-12 shrink-0 rounded-xl" />
        <div className="min-w-0 flex-1">
          <p className="truncate font-medium text-ink">{p.name}</p>
          <PriceTag cents={p.price_cents} compare={p.compare_at_price_cents} currency={p.currency} from={p.price_from} taxMode={p.display_mode} taxRateBps={p.tax_rate_bps} taxCollected={p.tax_collected} />
        </div>
        <button className="btn-primary shrink-0" disabled={!p.in_stock} onClick={onAdd}>
          {p.in_stock ? t("product.addToCart") : t("common.outOfStock")}
        </button>
      </div>
    </div>
  );
}
