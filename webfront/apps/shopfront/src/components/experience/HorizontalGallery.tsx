import { useRef } from "react";
import { Link } from "react-router-dom";
import { useI18n } from "@/i18n";
import { cn } from "@/lib/cn";
import { ProductCard } from "@/components/ui";
import type { Product } from "@/api/types";

/** Horizontal scroll-snap product strip with arrow controls (delaheart look). */
export function HorizontalGallery({
  eyebrow,
  title,
  items,
  to,
}: {
  eyebrow?: string;
  title: string;
  items: Product[];
  to?: string;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const { t } = useI18n();
  if (items.length === 0) return null;
  const scrollBy = (d: number) => ref.current?.scrollBy({ left: d * 300, behavior: "smooth" });
  return (
    <section className="py-14">
      <div className="mx-auto max-w-[1500px] px-4">
        <div className="mb-6 flex items-end justify-between gap-4">
          <div>
            {eyebrow && <p className="text-xs font-semibold uppercase tracking-[0.22em] text-cobalt-500">{eyebrow}</p>}
            <h2 className="font-serif text-2xl font-semibold text-ink sm:text-3xl">{title}</h2>
          </div>
          <div className="flex gap-2">
            <button
              type="button"
              aria-label={t("home.scrollLeft")}
              onClick={() => scrollBy(-1)}
              className="hidden h-10 w-10 items-center justify-center rounded-full border border-line text-ink-dim transition-colors hover:border-cobalt-300 hover:text-cobalt-700 sm:flex"
            >
              ←
            </button>
            <button
              type="button"
              aria-label={t("home.scrollRight")}
              onClick={() => scrollBy(1)}
              className="hidden h-10 w-10 items-center justify-center rounded-full border border-line text-ink-dim transition-colors hover:border-cobalt-300 hover:text-cobalt-700 sm:flex"
            >
              →
            </button>
          </div>
        </div>
        <div
          ref={ref}
          className={cn(
            "flex snap-x snap-mandatory gap-4 overflow-x-auto pb-4",
            "[scrollbar-width:none] [&::-webkit-scrollbar]:hidden",
          )}
        >
          {items.map((p) => (
            <div key={p.id} className="w-[230px] shrink-0 snap-start sm:w-[260px]">
              <ProductCard p={p} />
            </div>
          ))}
        </div>
        {to && (
          <div className="mt-4">
            <Link to={to} className="text-sm font-medium link-cobalt">
              {t("common.viewAll")} →
            </Link>
          </div>
        )}
      </div>
    </section>
  );
}
