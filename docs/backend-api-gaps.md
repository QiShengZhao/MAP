# MAP Shop 前端（React）所需后端 API 缺口清单

> 本文档记录 **`webfront/apps/shopfront/`**（青花瓷主题 React 商城前台）已经在前端写完、但**后端目前尚未实现**的接口。
> 前端已按"优雅降级"原则写好调用与空状态处理（无数据时显示占位提示），因此 **即使这些接口暂缺，前端也能正常构建与预览**。
> 补齐清单中的接口后，对应模块会自动填充真实数据。

## 现状速览

| 状态 | 接口 | 前端页面 |
|---|---|---|
| ✅ 已实现 | `GET /v1/shop/categories` | 首页分类、分类页 |
| ✅ 已实现 | `GET /v1/shop/products`（支持 `q/sort/category/limit` 等） | 商城、搜索、首页热门、分类页、相关推荐 |
| ✅ 已实现 | `GET /v1/shop/products/{slug}` | 商品详情 PDP |
| ✅ 已实现 | `GET /v1/shop/products/{slug}/reviews` | PDP 评价 |
| ✅ 已实现 | `POST /v1/shop/orders` | 结算 |
| ✅ 已实现 | `POST /v1/auth/login` · `/register` · `/request-code` | 账户登录/注册 |
| ⬜ 待补充 | 见下表 `POST /v1/shop/products/{slug}/reviews` 及更下方 | 晒单/评价写入、合集、博客、订阅、心愿单、联系、SPA 托管 |

---

## 一、必须补充的接口（P3–P5 交易/内容闭环）

### 1. 写评价
- **方法/路径**：`POST /v1/shop/products/{slug}/reviews`
- **请求体**：`{ rating: number(1-5), title?: string, body?: string, author?: string }`
- **返回**：`Review`
- **前端调用**：`shopApi.createReview()` → `useCreateReview`（PDP 评价区"写评价"按钮）
- **说明**：`GET` 评价已存在，缺 `POST`。

### 2. 商品合集（Collections）
- **方法/路径**：`GET /v1/shop/collections/{handle}`，`handle ∈ { sale, kits, new, trending, ... }`
- **返回**：`{ items: Product[], total: number }`
- **前端调用**：`shopApi.getCollection(handle)` → `useCollection`（预留）
- **说明**：当前前端用 `GET /v1/shop/products?on_sale=true` 与 `?collection=kits` 作**临时替代**（见 3、4），后端补 `collections` 资源后切换为正式接口更语义化。

### 3. 特惠筛选
- **方法/路径**：`GET /v1/shop/products?on_sale=true`
- **状态**：前端已用 `useSaleProducts()` 调用；若后端 `Product` 模型无 `on_sale` 布尔字段，需补充该字段或在 `shop_catalog` 增加 `on_sale` 查询参数。
- **前端页面**：`/sale` 特惠专区。

### 4. 套装筛选
- **方法/路径**：`GET /v1/shop/products?collection=kits`
- **状态**：前端已用 `useKits()` 调用；后端需支持 `collection` 参数或新增"套装"分类。
- **前端页面**：`/kits` 礼盒套装。

### 5. 全站评价流（晒单页）
- **方法/路径**：`GET /v1/shop/reviews?limit=&offset=`
- **返回**：`Review[]`
- **前端调用**：`shopApi.getAllReviews()` → `useAllReviews`（已设 `retry:false` 优雅降级）
- **前端页面**：`/reviews` 用户评价/晒单。

### 6. 博客 / 品牌志
- **方法/路径**：
  - `GET /v1/shop/blog?limit=&offset=&tag=` → `{ items: BlogPost[], total }`
  - `GET /v1/shop/blog/{slug}` → `BlogPost`
- **返回 `BlogPost`**：`{ id, slug, title, excerpt, body, cover_url, author, published_at, tag }`
- **前端调用**：`shopApi.getBlogPosts()` / `getBlogPost()` → `useBlogPosts` / `useBlogPost`
- **前端页面**：`/journal`（列表）、`/journal/{slug}`（文章详情）。

### 7. 邮件订阅
- **方法/路径**：`POST /v1/shop/newsletter/subscribe`
- **请求体**：`{ email: string, lang?: string }`
- **返回**：`{ ok: boolean }`
- **前端调用**：`shopApi.subscribeNewsletter()` → `useSubscribeNewsletter`（首页/页脚 Newsletter 组件，失败时显示"[后端待补]"提示）。

### 8. 推荐有礼 / 邀请
- **方法/路径**：`POST /v1/shop/referrals`
- **请求体**：`{ email: string, friend_email: string }`
- **返回**：`{ ok: boolean, code?: string }`
- **前端调用**：`shopApi.createReferral()` → `useCreateReferral`
- **前端页面**：`/refer` 邀请好友。

### 9. 联系表单
- **方法/路径**：`POST /v1/shop/contact`
- **请求体**：`{ name, email, message }`
- **前端**：`ContactPage` 目前仅做前端成功态，未真实提交（注释已标注 [后端待补]）。

### 10. 心愿单（服务端）
- **方法/路径**（建议）：
  - `GET /v1/shop/wishlist` → `string[]`（商品 id）
  - `POST /v1/shop/wishlist` `{ product_id }`
  - `DELETE /v1/shop/wishlist/{product_id}`
- **当前实现**：前端用 `localStorage`（`wishlistStore`）兜底，登录用户数据不跨设备同步。
- **前端页面**：`/wishlist`。补齐后可把 `useWishlist` 改为服务端存储。

---

## 二、部署相关缺口（P5 后端接管）

### 11. SPA 静态托管 + history fallback
- **需求**：React 应用构建产物（`dist/`）将覆盖 `backend/app/static/shopfront/`。
- **后端改动**：
  1. `main.py` 在现有 `app.mount("/", StaticFiles(directory=app/static, html=True))` 之前，为 `/shopfront/*` 增加 **SPA 回退**——任意非资源路径（不含 `.` 且非 `/v1`、`/internal`、`/healthz`）统一返回 `shopfront/index.html`，以支持前端路由（如 `/shopfront/product/xxx`）。
  2. `vite.config.ts` 已设 `base: "/shopfront/"`，产物资源路径正确。
- **说明**：`html=True` 的 `StaticFiles` 对未知路径返回 404，需额外兜底；或在构建产物里加 `200.html` 副本。

### 12. SEO / SSR（可选增强）
- 后端已具备 `sitemap.xml` / `llms.txt` / 商品与店铺 SSR 页面能力（见 README）。React 前台上线后，建议把 `/sitemap.xml` 的商品/分类 URL 切换为 `/shopfront/...` 路径，并保持 `llms.txt` 指向新前台。

---

## 三、前端已做的优雅降级（无需后端即可预览）

- 所有"待补充"接口在 hooks 层 `retry:false`，失败/缺数据时页面渲染空状态（`EmptyState`）而非崩溃。
- 心愿单、推荐链接生成本地实现，不依赖后端。
- 商品/分类/评价（读）走真实 `/v1/shop/*`；无数据库时显示占位提示。

## 四、补充顺序建议

1. **P3（交易闭环）**：#1 写评价、#9 联系表单。
2. **P4（内容与营销）**：#5 评价流、#6 博客、#7 订阅、#8 推荐、#10 心愿单。
3. **P5（上线）**：#2/#3/#4 合集与筛选语义化、#11 SPA 托管、#12 SEO。

> 实现时请保持响应结构与 `webfront/apps/shopfront/src/api/types.ts` 中 `Product / Category / Review / BlogPost` 一致；字段命名沿用现有 `price_cents / currency / image_url / rating{average,count} / stock / in_stock`。
