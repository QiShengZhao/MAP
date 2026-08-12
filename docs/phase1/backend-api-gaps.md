# MAP Shop 前后端对接现状（一期收口）

> 范围：**`webfront/apps/shopfront/`**（青花瓷主题 React 商城前台，部署在 `/store/`）与后端 `/v1/shop/*` 的完整对接。
> 本文档原为「前端写完、后端待补」的缺口清单；**2026-08-10 全部缺口已闭环**，现改为对接现状与设计约定的记录。

## 一、结论

前台 23 条路由所依赖的接口 **全部由后端真实提供**，无 mock 兜底、无「后端待补」占位。演示数据只在 `import.meta.env.DEV && VITE_USE_MOCK=1` 时启用；生产环境接口失败一律显式报错，不会用假商品把故障盖住。

## 二、闭环清单

| 能力 | 接口 | 承载服务 |
|---|---|---|
| 分类树 | `GET /v1/shop/categories` | shop_catalog |
| 商品列表（搜索/排序/标签/促销/分页） | `GET /v1/shop/products` | shop_catalog |
| 商品详情 | `GET /v1/shop/products/{id}` | shop_catalog |
| 商品合集 | `GET /v1/shop/collections/{handle}` | shop_catalog |
| 商品评价列表 | `GET /v1/shop/products/{id}/reviews` | shop_catalog |
| 全站晒单流 | `GET /v1/shop/reviews` | shop_catalog |
| 待评价清单 / 提交评价 | `GET /v1/shop/reviewable` · `POST /v1/shop/reviews` | shop_catalog |
| 品牌志列表 / 详情 | `GET /v1/shop/blog` · `GET /v1/shop/blog/{slug}` | shop_catalog |
| 邮件订阅 | `POST /v1/shop/newsletter/subscribe` | shop_catalog |
| 推荐有礼 | `POST /v1/shop/referrals` | shop_catalog |
| 心愿单 | `GET/POST /v1/shop/wishlist` · `DELETE /v1/shop/wishlist/{id}` | shop_catalog |
| 联系表单 | `POST /v1/shop/contact` | shop_support |
| 下单 | `POST /v1/shop/orders` | shop_order |
| 登录 / 注册 | `POST /v1/auth/login` · `/register` | backend |

运营面（平台管理端）：`/v1/platform/shop/blog`（文章 CRUD）、`/v1/platform/shop/newsletter`、`/v1/platform/shop/referrals`；商品的 `compare_at_price_cents`（划线价）与 `tags`（合集标签）已并入 `/v1/platform/products` 的创建与编辑。

## 三、设计约定（后续改动请遵守）

### 1. 响应信封由前端适配，不改后端
后端每个资源用自己的具名信封（`{products: []}` / `{categories: []}` / `{reviews: []}` / `{posts: []}`），不是统一的 `{items: []}`。旧版静态商城、管理端与大量测试都依赖这套形状，**不要为了迁就前端去改后端信封**——归一化在 `src/api/client.ts` 的 `pick()` 里做。

> 历史教训：前端早期的 `normList` 只认 `items`/`data`，解析 `{products: [...]}` 得到空数组却不抛异常，页面静默空白，连 mock 兜底都不触发。凡新增列表接口，务必在 `pick()` 里登记对应 key。

### 2. 评价必须「已购才能评」
`POST /v1/shop/reviews` 要求 `order_item_id` 属于本人已妥投订单、每行限评一次、先落 `pending` 由管理端审核。前台据 `GET /v1/shop/reviewable` 决定是否展示写评价入口——给所有人一个输入框、提交时再报 404 比不展示更让人困惑。

### 3. 合集的两种来源
`sale` / `new` / `trending` / `all` 由商品数据计算（划线价、创建时间、评分），其余 handle 一律按 `Product.tags` 取货。未知 handle 返回**空合集而非 404**：handle 由前端路由写死，404 会让整页报错。

标签匹配用带引号的整词片段（`%"kits"%`），避免 `kits` 命中 `kits-pro`。

### 4. 心愿单的登录/游客双态
登录用户走服务端 `shop_wishlist_items`；游客走 `localStorage`。**首次登录时把本地收藏合并上传**（见 `useWishlist`）——不合并的话，用户登录前挑的东西会在登录那一刻凭空消失。
已下架商品只从展示里消失、不删收藏行：下架可能只是暂时的。

### 5. 联系表单落客服工单台
`POST /v1/shop/contact` 建的是 `SupportTicket`（`order_id=None`），与售后报修同一个队列排 SLA，客服不需要再开一个收件箱。因为没有订单可验证，访问控制靠「同一邮箱未关闭咨询数 ≤ 5」。

### 6. 表归属
新增的四张表全部登记在 `backend/app/infra/db_bindings.py` 的 **CATALOG** 逻辑库：`shop_blog_posts` / `shop_newsletter_subscribers` / `shop_referrals` / `shop_wishlist_items`。理由是写方都是买家前台（shop_catalog 服务），且心愿单要与商品同库连查。迁移 `0077` 建表并重跑 `RLS_SQL` 补租户隔离。

## 四、遗留项（不阻塞一期）

- **`/shopfront/` 切换**：React 前台目前与旧版静态商城并行（`/store/` vs `/shopfront/`）。正式切换时需同步 `routes_seo.py` 的 canonical / sitemap / llms.txt 链接，并删除 `webfront/apps/shopfront/public/` 下的 `robots.txt` / `sitemap.xml`（子路径下爬虫读不到，以后端动态版本为唯一权威）。
- **社交分享卡片**：前台是客户端渲染 SPA，非 Google 爬虫与社交预览抓不到运行时注入的 meta。方案见 `docs/phase1/seo.md`（后端按 URL 注入 meta / SSG 预渲染）。
- **商品 `slug`**：`Product` 无 slug 字段，前台链接回落商品 id（`p.slug || p.id`），后端详情接口按 id 查。要做可读 URL 需另加字段与迁移。

## ErpWebsiteI18n 定位（2026-08-12）

`/v1/erp/website/i18n/*` 的多语言翻译落 `ErpWebsiteI18n` 表，消费方为
商家独立渠道站点（amazon/temu 等渠道站的站点/页面文案），语种码已统一为
规范码（zh-Hant → zh-TW）。平台前台（/store/）的内容多语言由平台 CMS 实体
（阶段 3 PlatformContent）承载，不消费 ErpWebsiteI18n。
