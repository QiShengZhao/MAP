import { BASE_PATH } from "@/lib/base";

// 站点级 SEO 配置。可通过构建变量覆盖（见 vite-env.d.ts）：
//   VITE_SITE_URL=https://your-domain.com  npm run build
//   VITE_OG_IMAGE=https://your-domain.com/store/og.png
export const SITE = {
  name: "MAP Shop",
  title: "MAP Shop · 青花瓷跨境商城",
  description:
    "MAP Shop 跨境多商家商城 —— 全球好物，青花瓷般典雅呈现。透明报价、预付税费、门到门实时追踪，让每一次跨境购物都温润而确定。",
  // 对外正式域名（部署时通过 VITE_SITE_URL 覆盖）
  url: (import.meta.env.VITE_SITE_URL as string | undefined) || "https://mapshop.example",
  // 前端挂载路径（由 vite.config.ts 的 base 派生，见 lib/base.ts）
  basePath: BASE_PATH,
  locale: "zh_CN",
  // 默认分享图（建议替换为 1200x630 的 PNG，见 docs/seo.md）
  image:
    (import.meta.env.VITE_OG_IMAGE as string | undefined) ||
    "https://mapshop.example/store/og-default.svg",
  twitter: "@mapshop",
};

export function pageUrl(path: string): string {
  return `${SITE.url}${SITE.basePath}${path.startsWith("/") ? path : "/" + path}`;
}
