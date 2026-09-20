# 前端性能与体验深度优化（MAP Shop · 综合商城 React 前台）

> 适用范围：仅前端（`webfront/apps/shopfront/`），后端缺口仍按 `docs/phase1/backend-api-gaps.md` 后续补齐。
> 本轮聚焦 **Core Web Vitals / 加载性能 / 交互体验**，与 `docs/phase1/seo.md`（可发现性）互补。

## 一、本轮落地的优化项

### 1. 路由级代码分割（首屏 JS 体积大幅下降）
- `src/App.tsx`：除首屏 `HomePage`（已抽离到 `src/components/home.tsx` 保持同步加载）外，其余 22 个页面全部改为 `React.lazy(() => import(...))` 动态导入。
- `<Routes>` 外包 `<Suspense fallback={<RouteFallback/>}>`，切换路由时显示骨架兜底，避免布局抖动。
- 效果：首屏只需加载 `App + Header/Footer + UI + SEO + i18n + API + HomePage` 与其依赖，原本与首屏无关的 14 个内容页（`/about`、`/journal`、`/policy/*` 等）与商品/分类/购物车等页面代码被推迟到访问时才下载。

### 2. 统一图片组件 `Img`（治理 CLS + 懒加载）
- 新增 `src/components/ui.tsx → <Img>`：
  - `ratio` 预留宽高比（`aspect-ratio`），图片未到达前就占位，**彻底消除累计布局偏移（CLS）**。
  - 默认 `loading="lazy"` + `decoding="async"`；首屏关键图可传 `priority` 设为 `eager`。
  - 加载中显示骨架脉冲，加载失败优雅降级为「综合商城」首字占位图。
- 已替换全部 `<img>` 用点：`ProductCard` / `CategoryCard` / 商品详情主图与缩略图 / 购物车 / 博客列表封面 / 博客文章封面。

### 3. 字体非阻塞加载（消除渲染阻塞）
- `index.html`：Google Fonts 的 `<link rel="stylesheet">` 改为 `media="print" onload="this.media='all'"` 模式，先用系统字体渲染、字体就绪后无缝切换（`display=swap` 保证无不可见文本期），并保留 `<noscript>` 兜底。
- 保留 `preconnect` 到 `fonts.googleapis.com` / `fonts.gstatic.com`。

### 4. 构建分包与产物优化（`vite.config.ts`）
- `target: "es2020"`：更现代的产出，体积更小。
- `manualChunks`：将 `react / react-dom / react-router-dom` 拆为 `react-vendor`，`@tanstack/react-query` 拆为 `query-vendor`；业务代码变更不会使框架包缓存失效，提升浏览器缓存命中率。
- `reportCompressedSize: false`、`chunkSizeWarningLimit: 900`，加快构建反馈。

### 5. 链接悬停预取（SmartLink）
- 新增 `src/router/preload.ts` + `src/router/SmartLink.tsx`：`<SmartLink>` 在鼠标**悬停或键盘聚焦**时，提前加载目标路由的代码块（去重，已预热则跳过）。
- 已接入 `ProductCard`、`CategoryCard`、`Breadcrumbs`、`Header`（导航/MegaMenu/购物车）、`Footer`。随后点击几乎瞬时切换。

### 6. 骨架屏接入关键 loading 态
- 商品列表 / 分类 / 搜索 / 套装 / 特惠 / 评价 / 博客列表 → 已有网格骨架。
- 本轮补充：商品详情页、博客文章详情页由纯 `Spinner` 升级为贴合版式的骨架屏。

## 二、验证

```bash
cd webfront/apps/shopfront
npm install
npm run typecheck   # tsc --noEmit，应无错误
npm run build       # vite build，产出分包 chunk
```

构建产物（`dist/`）预期包含：
- `react-vendor-*.js`、`query-vendor-*.js`（框架独立缓存）
- `shop-*.js` / `content-*.js`（页面按需 chunk）
- `index.html` / `robots.txt` / `sitemap.xml` / `favicon.svg` / `og-default.svg`

## 三、关键认知与后续建议

1. **SPA 的体验天花板**：当前为客户端渲染，首屏需下载并执行 JS 才出现内容。若要进一步压低 LCP/TTFB，建议走下列其一（详见 `docs/phase1/seo.md` 方案 A/B/C）：
   - **A. 后端按 URL 注入**首屏 HTML（meta + 关键内容），最利于社交分享卡片与 SEO；
   - **B. 构建期预渲染（SSG）**高频静态页（首页/分类/博客），Vite 可用 `vite-ssg` 或 `vite-plugin-ssr`；
   - **C. 预渲染服务**（如预渲染 SPA 到静态 HTML）。
2. **图片真实优化**：生产环境应将商品图走 CDN + `srcset`/WebP/AVIF，并在 `Img` 暴露 `srcSet` 支持响应式分辨率。当前 `Img` 已留好扩展位。
3. **字体进阶**：可自托管思源宋体/黑体子集（subset）以消除对 Google Fonts 的外部依赖与隐私顾虑。
4. **监控**：建议接入 Web Vitals（如 `web-vitals` 库）上报 LCP/CLS/INP，量化优化效果。
