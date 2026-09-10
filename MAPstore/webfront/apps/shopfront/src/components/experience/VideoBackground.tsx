import { useEffect, useRef, type ReactNode } from "react";
import { cn } from "@/lib/cn";
import { usePrefersReducedMotion } from "./Reveal";

/**
 * Full-bleed media stage. Without a merchant-owned video it renders the local
 * surface visual and issues no third-party media request.
 */
export function VideoBackground({
  src,
  poster,
  overlay,
  parallax = true,
  className,
  children,
}: {
  src?: string;
  poster?: string;
  overlay?: ReactNode;
  parallax?: boolean;
  className?: string;
  children?: ReactNode;
}) {
  const ref = useRef<HTMLDivElement>(null);
  const reduced = usePrefersReducedMotion();

  useEffect(() => {
    if (!parallax || reduced) return;
    const el = ref.current;
    if (!el) return;
    let raf = 0;
    const onScroll = () => {
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(() => {
        const rect = el.getBoundingClientRect();
        const offset = (rect.top + rect.height / 2 - window.innerHeight / 2) / window.innerHeight;
        el.style.setProperty("--py", `${(-offset * 10).toFixed(2)}%`);
      });
    };
    onScroll();
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => {
      window.removeEventListener("scroll", onScroll);
      cancelAnimationFrame(raf);
    };
  }, [parallax, reduced]);

  return (
    <div ref={ref} className={cn("relative overflow-hidden", className)}>
      <div className="absolute inset-0 video-fallback" aria-hidden />
      {src ? (
        <video
          className="absolute inset-0 h-full w-full object-cover"
          style={{ transform: "translateY(var(--py,0)) scale(1.14)" }}
          src={src}
          poster={poster}
          autoPlay
          muted
          loop
          playsInline
          onError={(event) => { event.currentTarget.style.display = "none"; }}
        />
      ) : null}
      {overlay}
      {children}
    </div>
  );
}
