import { Children, cloneElement, useEffect, useRef, useState, type ReactElement, type ReactNode } from "react";
import { cn } from "@/lib/cn";

/** Respect users who prefer reduced motion (a11y). */
export function usePrefersReducedMotion() {
  const [reduced, setReduced] = useState(false);
  useEffect(() => {
    const mq = window.matchMedia("(prefers-reduced-motion: reduce)");
    const update = () => setReduced(mq.matches);
    update();
    mq.addEventListener("change", update);
    return () => mq.removeEventListener("change", update);
  }, []);
  return reduced;
}

type RevealProps = {
  children: ReactNode;
  className?: string;
  variant?: "up" | "scale" | "left" | "right";
  delay?: number;
  id?: string;
  /**
   * 级联模式：进入视口后，直接子元素依次淡入上移。
   * 传入每两个子元素之间的间隔毫秒数（如 70）。
   * 开启后，wrapper 自身不再淡入，由子元素承接动画。
   */
  stagger?: number;
};

/**
 * Scroll-reveal wrapper. Fades/slides content in once it enters the viewport.
 * Adds `reveal-in` to toggle CSS; see marketplace.css for the transitions.
 */
export function Reveal({ children, className, variant = "up", delay = 0, id, stagger }: RevealProps) {
  const ref = useRef<HTMLDivElement>(null);
  const [shown, setShown] = useState(false);
  const reduced = usePrefersReducedMotion();
  const isStagger = typeof stagger === "number" && stagger > 0;

  useEffect(() => {
    const el = ref.current;
    if (!el) return;
    if (reduced) {
      setShown(true);
      return;
    }
    const io = new IntersectionObserver(
      (entries) => {
        entries.forEach((e) => {
          if (e.isIntersecting) {
            setShown(true);
            io.disconnect();
          }
        });
      },
      { threshold: 0.12, rootMargin: "0px 0px -8% 0px" },
    );
    io.observe(el);
    return () => io.disconnect();
  }, [reduced]);

  // 级联模式：把递增的 transition-delay 注入到每个直接子元素
  const body = isStagger
    ? Children.map(children, (child, i) => {
        if (!child || typeof child !== "object" || !("props" in child)) return child;
        const el = child as ReactElement<{ className?: string; style?: React.CSSProperties }>;
        return cloneElement(el, {
          className: cn("reveal-stagger-item", el.props.className),
          style: { ...el.props.style, transitionDelay: `${i * (stagger as number)}ms` },
        });
      })
    : children;

  const variantClass =
    variant === "scale" ? "reveal-scale" : variant === "left" ? "reveal-left" : variant === "right" ? "reveal-right" : "";

  const wrapClass = isStagger
    ? cn("reveal-group", shown && "reveal-in", className)
    : cn("reveal", variantClass, shown && "reveal-in", className);

  return (
    <div
      id={id}
      ref={ref}
      className={wrapClass}
      style={!isStagger && delay ? { transitionDelay: `${delay}ms` } : undefined}
    >
      {body}
    </div>
  );
}
