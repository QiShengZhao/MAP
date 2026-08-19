import { useCallback } from "react";
import { Link, type LinkProps } from "react-router-dom";
import { preloadRoute } from "./preload";

// 带“悬停/聚焦预取”的链接：鼠标移入或键盘聚焦时，提前加载目标路由的代码块，
// 使随后点击几乎瞬时切换（尤其对懒加载的二级页面效果明显）。
export function SmartLink({ to, onPointerEnter, onFocus, ...rest }: LinkProps) {
  const pre = useCallback(() => {
    if (typeof to === "string") preloadRoute(to);
  }, [to]);

  return (
    <Link
      to={to}
      onPointerEnter={(e) => {
        pre();
        onPointerEnter?.(e);
      }}
      onFocus={(e) => {
        pre();
        onFocus?.(e);
      }}
      {...rest}
    />
  );
}
