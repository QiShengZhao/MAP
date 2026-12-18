import { useLayoutEffect, type RefObject } from "react";

/** Inert every branch outside the modal, without changing existing inert regions. */
export function isolateDialog(dialog: HTMLElement) {
  const changed: Element[] = [];
  for (let node = dialog; node.parentElement && node !== document.body; node = node.parentElement) {
    for (const sibling of Array.from(node.parentElement.children)) {
      if (sibling === node || sibling.hasAttribute("inert")) continue;
      sibling.setAttribute("inert", "");
      changed.push(sibling);
    }
  }
  return () => changed.forEach(node => node.removeAttribute("inert"));
}

export function tabStops(container: HTMLElement) {
  return Array.from(container.querySelectorAll<HTMLElement>("a[href],button,input,select,textarea,[tabindex]"))
    .filter(node => {
      if (node.tabIndex < 0 || node.matches(":disabled") || node.closest('[hidden],[inert],[aria-hidden="true"]')) return false;
      const style = window.getComputedStyle(node);
      return style.visibility !== "hidden" && style.display !== "none";
    });
}

/** Native focus scrolling doesn't always account for sticky overlays, especially
 * after wrapping the header into a second row or opening the on-screen keyboard. */
export function useStickyOffsets(header: RefObject<HTMLElement>, sticky: boolean) {
  useLayoutEffect(() => {
    const bar = header.current;
    if (!bar) return;
    const root = document.documentElement;
    const measure = () => {
      const height = sticky ? Math.ceil(bar.getBoundingClientRect().height) : 0;
      root.style.setProperty("--shop-header-height", height + "px");
    };
    measure();
    const observer = typeof ResizeObserver === "function" ? new ResizeObserver(measure) : null;
    observer?.observe(bar);
    let frame: number | undefined;
    const reveal = (event: FocusEvent) => {
      const node = event.target;
      if (!(node instanceof HTMLElement) || !node.matches(":focus-visible") ||
          !node.closest("main,footer,.shop-global-utilities") ||
          node.matches("main") || node.closest('[aria-modal="true"],dialog,.pdp-sticky')) return;
      if (frame !== undefined) window.cancelAnimationFrame(frame);
      frame = window.requestAnimationFrame?.(() => {
        if (document.activeElement !== node) return;
        const rect = node.getBoundingClientRect();
        const top = (sticky ? bar.getBoundingClientRect().bottom : 0) + 8;
        const dock = document.querySelector('.shop-bottom-nav,.pdp-sticky[aria-hidden="false"]')?.getBoundingClientRect();
        const bottom = (dock?.height ? dock.top : window.innerHeight) - 8;
        if (!rect.height || rect.height > bottom - top) return;
        const delta = rect.top < top ? rect.top - top : Math.max(0, rect.bottom - bottom);
        if (delta) window.scrollBy({ top: delta, behavior: "instant" });
      });
    };
    document.addEventListener("focusin", reveal);
    return () => {
      document.removeEventListener("focusin", reveal);
      if (frame !== undefined) window.cancelAnimationFrame(frame);
      observer?.disconnect();
      root.style.removeProperty("--shop-header-height");
    };
  }, [header, sticky]);
}
