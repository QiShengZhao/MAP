import { BASE_PATH } from "@/lib/base";

// 站点级 SEO 配置。可通过构建变量覆盖（见 vite-env.d.ts）：
//   VITE_SITE_URL=https://your-domain.com  npm run build
//   VITE_OG_IMAGE=https://your-domain.com/store/og.png
export const SITE = {
  name: "MAP Shop",
  title: "MAP Shop · 青花瓷跨境商城",
  description:
    "MAP Shop 跨境商城 —— 支持 22 种语言；可配送目的地、真实运费与时效以结账报价为准，关税、税费及报关费可能由承运商在交付时收取。",
  // 对外正式域名（部署时通过 VITE_SITE_URL 覆盖）
  url: (import.meta.env.VITE_SITE_URL as string | undefined) || "https://shop.metaflowing.com",
  // 前端挂载路径（由 vite.config.ts 的 base 派生，见 lib/base.ts）
  basePath: BASE_PATH,
  locale: "zh_CN",
  // 默认分享图（建议替换为 1200x630 的 PNG，见 docs/seo.md）
  image:
    (import.meta.env.VITE_OG_IMAGE as string | undefined) ||
    "https://shop.metaflowing.com/store/og-default.svg",
  twitter: "@mapshop",
};

export function pageUrl(path: string): string {
  return `${SITE.url}${SITE.basePath}${path.startsWith("/") ? path : "/" + path}`;
}
