# MAP Shop 前端 SEO 与可发现性（深度优化）

> 范围：仅前端（React 商城前台 `webfront/apps/shopfront`）。后端接口缺口仍按计划后续补齐。
> 关联文档：`docs/phase1/backend-api-gaps.md`（含 P5 SPA fallback 与动态 sitemap 服务端项）。

## 已落地的能力

### 1. 按路由动态 Head / Meta（`src/seo/`）
- `useSeo(props)`：在 SPA 路由切换时更新 `<title>`、description、canonical、Open Graph、Twitter Card，并按需注入**页面级 JSON-LD**。
- `GlobalSeo`：跨路由常驻注入 **Organization** 与带站点搜索动作的 **WebSite** 结构化数据。
- 配置集中在 `src/seo/site.ts`：站点名、默认标题/描述、locale、默认分享图、Twitter 账号，以及可通过构建变量覆盖的对外域名：
  ```bash
  VITE_SITE_URL=https://your-domain.com npm run build
  VITE_OG_IMAGE=https://your-domain.com/store/og.png npm run build
  ```

### 2. 结构化数据（JSON-LD）
| 页面 | 注入类型 |
| --- | --- |
| 全站（常驻） | `Organization` + `WebSite`(SearchAction) |
| 商品详情 `/product/:slug` | `Product`(Offer / AggregateRating) + `BreadcrumbList` |
| 分类 `/c/:slug` | `BreadcrumbList` |
| 博客文章 `/journal/:slug` | `BlogPosting` + `BreadcrumbList` |
| 购物车 / 结账 / 账户 / 心愿单 / 推荐 / 搜索 / 404 | `robots: noindex,nofollow` |

### 3. robots.txt 与 sitemap.xml（`public/`）
- `public/robots.txt`：放行全站，屏蔽购物车/结账/账户/心愿单/推荐等私有与低质路由，并声明 sitemap 位置。
- `public/sitemap.xml`：覆盖全部可索引的**静态路由**，并标注动态路由（商品/分类/博客）应由后端动态生成。
- 构建时 Vite 将原样拷贝 `public/` 到产物目录，即对外位于 `/store/robots.txt`、`/store/sitemap.xml`。
  ⚠️ 爬虫只读站点根的 `/robots.txt` 与 `/sitemap.xml`（后端 `routes_seo.py` 动态生成的权威版本），
  子路径下这两个文件不会被抓取；正式切换到 `/store/` 后应删除 `public/` 里的副本，避免与权威版本冲突。

### 4. 基础索引友好项
- `index.html` 补充 favicon、基线 OG/Twitter 标签（运行时被 `useSeo` 覆盖）、`theme-color`。
- 全站采用语义化 `h1`/`h2`、`<article>`、`<nav>`、`<main>`，利于无障碍与抓取。

## 如何本地验证
```bash
cd webfront/apps/shopfront
npm run dev          # http://localhost:5180/ ，用浏览器「查看网页源代码」只能看到 SPA 壳
                    # 实际 meta 由 JS 注入 —— 用「检查」面板 Elements 查看 <head>
npm run typecheck    # tsc --noEmit
npm run build        # 直接产出到 backend/app/static/store/，线上路径 /store/
```
推荐用 Google 的 [Rich Results Test](https://search.google.com/test/rich-results) 与 [Twitter Card Validator](https://cards-dev.twitter.com/validator) 验证结构化数据与社交卡片。

## 关键认知：SPA 的 SEO 边界
当前为**客户端渲染 SPA**：
- ✅ Google 能执行 JS 并索引动态 meta/JSON-LD（已满足主流搜索收录）。
- ⚠️ Bing、百度及**社交分享卡片（微信/Telegram/FB 等）通常不执行 JS**，它们抓取的是 `index.html` 的静态壳 —— 此时所有路由都只拿到基线 meta，且动态商品/文章 URL 无独立 `<head>`。

要彻底解决「社交分享预览」与「非 Google 搜索引擎」，需让**服务端**为每个 URL 输出定制化 `<head>`。以下方案按成本递增：

### 方案 A（推荐，最小改动）：后端按 URL 注入 meta
- 商城由 `backend/app/static/store/` 托管，`app/main.py` 的 `store_spa` 已提供 history fallback。
  剩余工作是对商品/博客等真实 URL，在返回入口 HTML 前查询后端数据并注入 OG/meta（SPA 仍负责交互）——
  可复用 `routes_seo.py` 里已有的 `_inject_home` 占位符注入思路。
- 优点：无需改动前端技术栈；社交卡片、Bing/百度即时生效。
- 已在 `docs/phase1/backend-api-gaps.md` 的 **P5** 项中跟踪（history fallback 已完成，meta 注入待补）。

### 方案 B：构建期预渲染（SSG）
- 引入 `vite-plugin-ssr` / `@preact/preset-vite(prerender)` / `react-snap`，在 `vite build` 时对已知静态路由产出静态 HTML（含完整 `<head>`）。
- 动态路由（商品/文章）仍建议结合方案 A 或构建期读取 API 预渲染。
- 优点：零运行时成本、社交/搜索引擎全覆盖；代价：构建变重、需处理数据获取。

### 方案 C：独立预渲染服务
- 部署期用 headless Chromium 对线上 URL 抓取并缓存 HTML 快照，反向代理优先返回快照。
- 适合已有大型 SPA、不愿改代码的场景。

## 待办（后端，按计划后续）
1. 动态 `sitemap.xml`：合并静态路由 + 商品/分类/博客全量 URL（后端路由）。
2. P5：SPA history fallback + 按 URL 注入 OG/meta（方案 A）。
3. 向 Google Search Console / Bing Webmaster 提交 `https://<domain>/sitemap.xml`（后端动态生成的权威版本）。
4. 将 `og-default.svg` 替换为 **1200×630 PNG**（社交平台对 SVG 支持差）：
   ```bash
   # 示例：用 rsvg-convert / ImageMagick / 在线工具将 og-default.svg 栅格化
   rsvg-convert -w 1200 -h 630 public/og-default.svg -o public/og.png
   ```
   并在 `site.ts` 设置 `VITE_OG_IMAGE`。

## 文件索引
- `src/seo/site.ts` — 站点配置（含构建变量覆盖）
- `src/seo/meta.ts` — head 标签底层操作（幂等）
- `src/seo/schema.ts` — Product / BreadcrumbList / BlogPosting 构造器
- `src/seo/useSeo.ts` — `useSeo` 钩子 + `GlobalSeo` 全局结构化数据
- `src/App.tsx` — 挂载 `<GlobalSeo />`
- `src/pages/shop.tsx` / `src/pages/content.tsx` — 各路由 `useSeo` 调用
- `public/robots.txt` · `public/sitemap.xml` · `public/favicon.svg` · `public/og-default.svg`
