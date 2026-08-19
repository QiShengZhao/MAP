import { useEffect, useRef, useState, type ReactNode } from "react";
import { cn } from "@/lib/cn";
import { usePrefersReducedMotion } from "./Reveal";

/**
 * Reliable public sample clips used as placeholders until real brand video is
 * dropped in. They demonstrate the actual video behaviour (autoplay / scroll).
 * Swap `DEMO_VIDEOS` for your CDN assets in production.
 */
export const DEMO_VIDEOS = {
  hero: "https://commondatastorage.googleapis.com/gtv-videos-bucket/sample/ForBiggerBlazes.mp4",
  scroll: "https://commondatastorage.googleapis.com/gtv-videos-bucket/sample/ForBiggerJoyrides.mp4",
  product: "https://commondatastorage.googleapis.com/gtv-videos-bucket/sample/ForBiggerEscapes.mp4",
};

/**
 * Full-bleed autoplay video with a graceful cobalt-gradient fallback when the
 * source fails (offline / blocked). Optional scroll parallax on the media.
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
  const [failed, setFailed] = useState(false);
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
      {src && !failed ? (
        <video
          className="absolute inset-0 h-full w-full object-cover"
          style={{ transform: "translateY(var(--py,0)) scale(1.14)" }}
          src={src}
          poster={poster}
          autoPlay
          muted
          loop
          playsInline
          onError={() => setFailed(true)}
        />
      ) : (
        <div className="absolute inset-0 video-fallback" aria-hidden />
      )}
      {overlay}
      {children}
    </div>
  );
}
