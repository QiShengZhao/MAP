import { cn } from "@/lib/cn";

/** Infinite horizontal scrolling text band (delaheart-style brand statement). */
export function Marquee({ items, className }: { items: string[]; className?: string }) {
  const row = [...items, ...items];
  return (
    <div className={cn("relative overflow-hidden border-y border-line bg-action-900 py-3 text-action-50", className)}>
      <div className="marquee-track flex w-max gap-12">
        {row.map((t, i) => (
          <span key={i} className="flex items-center gap-12 text-sm font-medium uppercase tracking-[0.22em]">
            {t}
            <span className="text-action-400">✦</span>
          </span>
        ))}
      </div>
    </div>
  );
}
