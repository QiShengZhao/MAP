import { useEffect, useRef, useState } from "react";
import { cn } from "@/lib/cn";
import { DEMO_VIDEOS } from "./VideoBackground";
import { usePrefersReducedMotion } from "./Reveal";

export type ScrollyStep = { kicker: string; title: string; sub?: string };

/**
 * "Video scroll page" — the signature delaheart-style scrollytelling block.
 * A tall section pins a full-screen video; as the user scrolls, the video
 * scrubs through its timeline (currentTime = progress * duration) and the
 * caption steps through `steps`. If the video source is unavailable it falls
 * back to a scroll-reactive cobalt gradient stage so the interaction still reads.
 */
export function ScrollyVideo({
  src = DEMO_VIDEOS.scroll,
  poster,
  steps,
  className,
}: {
  src?: string;
  poster?: string;
  steps: ScrollyStep[];
  className?: string;
}) {
  const wrap = useRef<HTMLDivElement>(null);
  const videoRef = useRef<HTMLVideoElement>(null);
  const [progress, setProgress] = useState(0);
  const [failed, setFailed] = useState(false);
  const reduced = usePrefersReducedMotion();

  useEffect(() => {
    const el = wrap.current;
    if (!el) return;
    let raf = 0;
    const update = () => {
      const rect = el.getBoundingClientRect();
      const total = rect.height - window.innerHeight;
      const p = total > 0 ? Math.min(1, Math.max(0, -rect.top / total)) : 0;
      setProgress(p);
      const v = videoRef.current;
      if (v && v.duration && !failed) {
        try {
          v.currentTime = p * v.duration;
        } catch {
          /* ignore */
        }
      }
    };
    const onScroll = () => {
      cancelAnimationFrame(raf);
      raf = requestAnimationFrame(update);
    };
    update();
    window.addEventListener("scroll", onScroll, { passive: true });
    return () => {
      window.removeEventListener("scroll", onScroll);
      cancelAnimationFrame(raf);
    };
  }, [failed]);

  const idx = Math.min(steps.length - 1, Math.max(0, Math.floor(progress * steps.length)));
  const step = steps[idx];

  return (
    <div ref={wrap} className={cn("relative", className)} style={{ height: `${steps.length * 90}vh` }}>
      <div className="sticky top-0 flex h-screen items-center justify-center overflow-hidden">
        {src && !failed ? (
          <video
            ref={videoRef}
            className="absolute inset-0 h-full w-full object-cover"
            src={src}
            poster={poster}
            muted
            playsInline
            preload="auto"
            onError={() => setFailed(true)}
          />
        ) : (
          <div
            className="absolute inset-0 video-fallback"
            style={{ transform: reduced ? undefined : `scale(${1 + progress * 0.35})` }}
            aria-hidden
          />
        )}
        <div className="absolute inset-0 bg-gradient-to-t from-ink/70 via-ink/30 to-ink/40" />
        <div className="relative z-10 mx-auto max-w-2xl px-6 text-center text-white">
          <div className="mb-3 text-xs font-semibold uppercase tracking-[0.28em] text-cobalt-100">{step.kicker}</div>
          <h2 className="font-serif text-3xl font-semibold sm:text-5xl">{step.title}</h2>
          {step.sub && <p className="mx-auto mt-4 max-w-md text-cobalt-50/90">{step.sub}</p>}
          <div className="mt-7 flex justify-center gap-2">
            {steps.map((_, i) => (
              <span
                key={i}
                className={cn("h-1.5 rounded-full transition-all duration-300", i === idx ? "w-8 bg-white" : "w-1.5 bg-white/40")}
              />
            ))}
          </div>
        </div>
      </div>
    </div>
  );
}
