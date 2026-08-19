import { useEffect, useState } from "react";

/**
 * 顶部细进度条，随页面滚动填充（钴蓝渐变）。
 * 纯展示元素，aria-hidden；reduced-motion 下仍更新宽度（无过渡）。
 */
export function ScrollProgress() {
  const [pct, setPct] = useState(0);

  useEffect(() => {
    const update = () => {
      const el = document.documentElement;
      const max = el.scrollHeight - el.clientHeight;
      setPct(max > 0 ? (el.scrollTop / max) * 100 : 0);
    };
    update();
    window.addEventListener("scroll", update, { passive: true });
    window.addEventListener("resize", update);
    return () => {
      window.removeEventListener("scroll", update);
      window.removeEventListener("resize", update);
    };
  }, []);

  return (
    <div className="scroll-progress" style={{ width: `${Math.min(100, pct)}%` }} aria-hidden="true" />
  );
}
