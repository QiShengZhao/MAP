import type { ComponentType } from "react";
import { BASE_PATH } from "@/lib/base";

// 每个路由对应的页面动态导入 thunk。
// 同一文件（shop.tsx / content.tsx）内的多个页面共享一个 chunk，
// 因此这里按“模块”聚合；预取时只需要触发对应 chunk 的加载。
type Thunk = () => Promise<{ default: ComponentType<any> }>;

const shop = () => import("@/pages/shop");
const content = () => import("@/pages/content");

// 路由段 → 需要预加载的 chunk 加载器（去重后真正发起请求）
const chunkLoaders: Record<string, Thunk> = {
  shop: () => shop().then((m) => ({ default: m.ShopPage })),
  category: () => shop().then((m) => ({ default: m.CategoryPage })),
  product: () => shop().then((m) => ({ default: m.ProductPage })),
  compare: () => shop().then((m) => ({ default: m.ComparePage })),
  cart: () => shop().then((m) => ({ default: m.CartPage })),
  checkout: () => shop().then((m) => ({ default: m.CheckoutPage })),
  search: () => shop().then((m) => ({ default: m.SearchPage })),
  account: () => shop().then((m) => ({ default: m.AccountPage })),
  "orders-detail": () => shop().then((m) => ({ default: m.OrderDetailPage })),
  about: () => content().then((m) => ({ default: m.AboutPage })),
  contact: () => content().then((m) => ({ default: m.ContactPage })),
  faq: () => content().then((m) => ({ default: m.FaqPage })),
  policy: () => content().then((m) => ({ default: m.PolicyPage })),
  coverage: () => content().then((m) => ({ default: m.CoveragePage })),
  tutorials: () => content().then((m) => ({ default: m.TutorialsPage })),
  refer: () => content().then((m) => ({ default: m.ReferPage })),
  kits: () => content().then((m) => ({ default: m.KitsPage })),
  sale: () => content().then((m) => ({ default: m.SalePage })),
  wishlist: () => content().then((m) => ({ default: m.WishlistPage })),
  reviews: () => content().then((m) => ({ default: m.ReviewsPage })),
  journal: () => content().then((m) => ({ default: m.BlogPage })),
  "journal-article": () => content().then((m) => ({ default: m.BlogArticlePage })),
  notfound: () => content().then((m) => ({ default: m.NotFoundPage })),
};

// 路径 → chunk key（兼容带 basename 的完整路径与路由内相对路径）
function keyFor(path: string): string | null {
  const stripped = BASE_PATH && path.startsWith(BASE_PATH)
    ? path.slice(BASE_PATH.length)
    : path;
  const seg = stripped.split("/").filter(Boolean)[0] ?? "";
  if (seg === "") return null; // 首页为同步加载，无需预取
  if (seg === "c") return "category";
  if (seg === "product") return "product";
  if (seg === "orders" && stripped.split("/").filter(Boolean).length > 1) return "orders-detail";
  if (seg === "journal") return stripped.includes("/journal/") ? "journal-article" : "journal";
  return chunkLoaders[seg] ? seg : null;
}

const warmed = new Set<string>();

// 悬停/聚焦时调用：仅首次真正发起 chunk 请求，之后命中缓存（Set）直接跳过
export function preloadRoute(path: string) {
  const key = keyFor(path);
  if (!key || warmed.has(key)) return;
  warmed.add(key);
  chunkLoaders[key]?.().catch(() => warmed.delete(key));
}
