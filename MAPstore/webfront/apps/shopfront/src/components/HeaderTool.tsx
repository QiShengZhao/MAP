import { useLayoutEffect, useState, type ReactNode } from "react";
import { createPortal } from "react-dom";

// Only the trigger belongs in the header. Keep the consent notice in normal
// document flow and the support dialog outside the sticky stacking context.
export function HeaderTool({ children, inFlow = false }: { children: ReactNode; inFlow?: boolean }) {
  const [target, setTarget] = useState<HTMLElement | null>(null);
  useLayoutEffect(() => { setTarget(document.getElementById("shop-header-tools")); }, []);
  return target && !inFlow ? createPortal(children, target) : children;
}
