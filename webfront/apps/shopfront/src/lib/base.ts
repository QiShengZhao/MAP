// SPA 挂载路径的单一事实源：由 vite.config.ts 的 `base` 注入
// （import.meta.env.BASE_URL 形如 "/store/"，dev 下为 "/"）。
// 换挂载路径只需改 vite base，路由 basename / 预取 / SEO 绝对链接自动跟随。
export const BASE_PATH = (import.meta.env.BASE_URL || "/").replace(/\/+$/, "");

/** react-router 的 basename（根路径时须为 "/"，空串会被判为无 basename） */
export const ROUTER_BASENAME = BASE_PATH || "/";
