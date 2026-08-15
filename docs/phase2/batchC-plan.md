# 二期批次 C · 转化（任务级实施计划）

日期：2026-08-14
周期：**10 周** · 工作量约 **76 人日** · 需约 **1.5 人并行**
上游：`docs/phase2/plan.md` §5.2 · `docs/phase2/dev/commerce.md` §4.3 · `docs/phase2/batch0-plan.md` §12 · `docs/phase2/batchB-plan.md` §11 W8

> 本文档的输入是**批次 B 结束时对现网代码的实测**，不是对上游文档的转述。凡与上游文档冲突处以本文档为准，冲突项列在 §0。

---

## 0. 本次细化推翻了什么

四处上游文档与代码不符，**照文档排期会做错事或重复建设**：

| 上游文档说 | 实测 | 影响 |
|---|---|---|
| 「站内搜索现状几乎为零」<br>`commerce.md` §4.3 | **已经有半成品。** `GET /v1/shop/products?q=` 对 `name`/`description` 做 `LOWER LIKE`（`shop_catalog/api.py:143-146`）；前台有 `/search`（`shop.tsx:SearchPage`）；`/v1/shop/track` 已收 `event=search` 写入 `analytics_events.meta.query` | 「从零做搜索页」不存在。真正缺的是 **tsvector / 分面 / 同义词 / 零结果兜底**，以及 **搜索词独立落表**（JSON 里的 query 不能当需求信号） |
| 「店铺装修：首页模块固定」 | **已有站点 CMS。** `ErpWebsiteSite`（导航/轮播/SEO）+ `ErpWebsitePage`（slug 页）+ ERP `WebsitePage.tsx` | 不是从零做 CMS。缺的是**前台可配置模块、主题、落地页 A/B**，以及这些配置真正驱动 `/shopfront` 而不是只存在商家后台 |
| 「评价与 UGC：只有审核」 | **已购才能评 + pending 待审已经落地。** `ProductReview` 有 `order_item_id` 唯一约束、`status`、商家回复；`/reviewable` 只放行已妥投未评行 | 「实现评价」不存在。缺的是图文、邀请、Q&A。前台 mock 已有 `photos`，API 没有——接上 mock 会静默丢图 |
| 「SSR/预渲染：解决 SPA 社交卡片」 | **商品/列表/分类/店铺/首页 SSR 与 `llms.txt`/`sitemap` 已有**（`routes_seo.py`）。缺口收窄为：SPA 分享卡片、非 Google 爬虫、**商品 URL 仍是 id 不是 slug** | 不要重做 SSR 管道。C7 只补缺口；slug 是 C2，SSR 跟着改 canonical |

🔴 按 batch0-plan §8 的纪律**契约文档不改**。上述是 `dev/commerce.md` 的事实性勘误，不是契约变更。

---

## 1. 准入判据

批次 C 的主题是「**人找得到货、愿意下单、搜过的词永不丢失**」。任务分三类，优先级严格递减：

| 类 | 判据 | 任务 |
|---|---|---|
| **数据不可追溯** | 今天不开始记录，这段时间的需求信号永远拿不回来 | **C0**（搜索词落表） |
| **结构性阻塞** | 不先改，后面的 SEO/搜索/促销要返工 | C1 · C2 |
| **功能补齐** | 文档列的批次 C 交付物 | C3–C7 |

**C0 必须本周清零，不得跨周**——与批次 A 的 N1–N4 同一条理由。

---

## 2. C0 · 搜索词落表（前置，2 人日）🪝

### 2.1 现状（实测）

- `event=search` 已在 `ANALYTICS_EVENTS` 白名单里，写入 `analytics_events.meta.query`。
- `SearchPage` 在 `q` 变化时 `trackShopEvent("search", { query })`，**不传 `results_count`**，结果返回前就上报。
- ERP overview 的 `top_searches` 从 `analytics_events.meta.query` 聚合（`test_analytics_events.py:104`）。这是看板，不是需求信号表。
- `analytics_events` **没有 `env` 列**，query 埋在 JSON 里——不能高效回答「搜了什么而目录里没有」（`results_count=0` 的查询）。

commerce.md §5 的契约是独立表：`(tenant, env, query, results_count, clicked_product_id, ts)`。**不要把 JSON 埋点升格成这张表**——以后选品 agent 要按 `results_count=0` 扫缺口，JSON 扫不起。

### 2.2 为什么不写在 catalog

`list_products` 知道 `total`，写在那里 `results_count` 最准。但 `shop_search_queries` 跟漏斗走 **ORDER 库**（与 `shop_funnel_events` / `analytics_events` 同命运），而 catalog **不允许直查外域表**（`test_db_boundaries.py` 白名单已清空）。跨库写要走 RPC，C0 不引入新 RPC。

写入点复用现成的 `POST /v1/shop/track`（order 服务、ORDER 会话、已有限流）。`results_count` 由前端在结果返回后补报；没报就记 `-1`（未知），**不要用 0 表示未知**——0 是「搜了但目录没有」，那正是最值钱的信号。

### 2.3 任务

| ID | 内容 | 预估 |
|---|---|---|
| C0-1 | 新建 `shop_search_queries`：`tenant_id` / `env` / `session_id` / `query` / `query_norm` / `results_count` / `clicked_product_id`；索引 `(tenant_id, env, created_at)` + `(tenant_id, query_norm)` | 0.5d |
| C0-2 | `track` 收到 `search` 且 `meta.query` 非空 → 插入一行；`search_click` → 按 session + `query_norm` 回填最近一条未点击行的 `clicked_product_id`（先点生效，不覆盖） | 0.5d |
| C0-3 | 前台：`SearchPage` 在列表返回后上报 `{query, results_count}`；结果卡片点击上报 `search_click` | 0.5d |
| C0-4 | 测试：空 query 不写；零结果记 0；未知记 -1；点击回填；跨租户隔离；`db_bindings` 登记 | 0.5d |

> **C0 已交付**（2026-08-14，迁移 `0092`）：`ShopSearchQuery` + `/v1/shop/track` 的 `search`/`search_click` 写入；前台 `SearchPage` 等列表返回后带 `results_count` 上报，卡片点击回填。未知用 `-1`，零命中用 `0`。`analytics_events` 继续双写。


### 2.4 关键约定

- **表属 ORDER 库。** `db_bindings.py` 紧挨 `analytics_events` 登记。迁移重跑 `RLS_SQL`。
- **`query` 存原文（去首尾、最长 128），`query_norm` 存 lower + 压缩空白。** 聚合走 `query_norm`，原文留给人看。
- **同 session 搜两次 = 两行。** 需求信号是「搜了几次」不是「有哪些不重复的词」。
- **`env` 取 `settings.ENV`。** 漏斗表有 `env` 列但 `/track` 今天没传，一律默认 `prod`——搜索词表不要再踩这个坑，启动就写入真实环境（测试即 `test`）。
- **不要改 `/track` 的 204。** 点击回填靠 session + query 匹配，不靠返回 id。前端 fire-and-forget 保持不变。
- **`analytics_events` 继续双写**（看板不破）。新表是需求信号，旧表是行为日志，职责不同。

---

## 3. C1 · 站内搜索（12 人日）

### 3.1 现状（实测）

- 唯一索引 `ix_products_tenant_name (tenant_id, name)`。模型注释已写明「前导通配符 ILIKE 仍需 pg_trgm」。
- 现网实现正是 `LOWER LIKE '%kw%'`——商品量上去就是全表扫。
- 无分面（类目/价格/标签在 SQL 里是独立过滤，不是搜索结果上的聚合）。
- 无同义词、无拼写纠错、无零结果兜底（空结果就是 `EmptyState`）。
- 20 语种：`names`/`descriptions` 是 JSON。`q` 只打英文 `name`/`description`，日文搜英文站会 0 命中。

### 3.2 任务

| ID | 内容 | 预估 |
|---|---|---|
| C1-1 | PG `pg_trgm` + `name`/`description` 的 GIN trgm 索引；SQLite 测试走 LIKE 回落（迁移用 `has_table` 守卫） | 2d |
| C1-2 | `tsvector` 生成列（`name` + `description` + `tags` 拼接）+ GIN；`q` 走 `plainto_tsquery`，无命中再回落 trgm 相似 | 3d |
| C1-3 | 分面：在当前过滤结果上聚合 `category_id` / 价格桶 / `tags`，随列表返回 `facets` | 2d |
| C1-4 | 同义词表 `shop_search_synonyms (tenant_id, term, aliases[])` + 查询展开；ERP 可程序化写入（C3 同纪律） | 2d |
| C1-5 | 零结果兜底：放宽到 trgm 相似 Top-N + 「您是不是要找」；**仍然记 `results_count=0`**（兜底不是命中） | 2d |
| C1-6 | 测试：中英查询、零结果、分面计数、同义词展开、索引存在（跳过 sqlite） | 1d |

> **C1 已交付**（2026-08-15）：C1-1/1-2/1-3/1-5/1-6 见迁移 `0094`。**C1-4** 见迁移 `0095`：`shop_search_synonyms` + `expand_query` 按租户展开；ERP ` /v1/erp/shop/search-synonyms` 只是薄封装。

### 3.3 关键约定

- **先 PG 原生，不上 Meilisearch。** commerce.md 写了「20 语种相关性不达标再评估」。C1 用 trgm + tsvector 验证；不够再开独立服务，那是批次 C 结束后的产品决策。
- **JSON 多语言字段不进 tsvector 第一版。** 把 `names` JSON 拆进生成列要锁表。C1 先打 `name`/`description`/`tags`；多语言召回用 trgm 对 `name` 的补救，完整方案随 C2 slug 的 i18n URL 一起评估。
- **分面计数必须是过滤后的。** 选了类目再出价格桶，桶里的数字是该类目下的，否则前台筛选会骗用户。
- **同义词写入必须走服务层函数**（与 C3 促销同一条钩子纪律），不能只有 SQL/UI。

---

## 4. C2 · 商品 slug（5 人日）

### 4.1 现状（实测）

- `Product` **无 `slug` 列**。分类有、店铺有、CMS 页有。
- 前台已经在赌它存在：`p.slug || p.id`（`ui.tsx:105`、`shop.tsx:133`）。API 不返回 slug 时静默回落 id，SEO 受损但页面不炸。
- SSR/sitemap/llms.txt 全部用 `/product/{id}`（`routes_seo.py:323` 等）。
- `GET /products/{product_id}` 只 `db.get(Product, product_id)`，slug 查会 404。

### 4.2 任务

| ID | 内容 | 预估 |
|---|---|---|
| C2-1 | `Product.slug` + 唯一约束 `(tenant_id, slug)`；存量用 name slugify，冲突加短后缀 | 2d |
| C2-2 | 创建/更新时生成；API `_product_public` 输出 `slug`；详情按 id **或** slug 解析 | 1d |
| C2-3 | SSR / sitemap / llms.txt / JSON-LD 改用 slug；旧 `/product/{id}` **301** 到 slug | 1d |
| C2-4 | 测试：唯一冲突、id 与 slug 都能打开、301、sitemap 不再出现裸 id（新建商品） | 1d |

> **C2 已交付**（2026-08-15，迁移 `0093`）：`Product.slug` + `(tenant_id, slug)` 唯一；详情 id/slug 均可；SSR/sitemap/llms.txt 用 slug；旧 `/product/{id}` 301。订单/库存/评价外键仍是 `product_id`。

### 4.3 关键约定

- **slug 不可变除非显式改。** 改了必须留 301，外链不能 404。
- **不要把 slug 当 id 用。** 订单行、库存、评价外键继续用 `product_id`。
- 前台 `pick()` 若有商品字段白名单，**必须登记 `slug`**（commerce.md §6.1）。

---

## 5. C3 · 促销引擎（18 人日）🪝

### 5.1 现状（实测）

- `ShopCoupon`：`kind` ∈ `{percent, fixed}`，外加 `min_subtotal_cents` / `max_uses` / `expires_at`。
- 校验在 `shop_common._validate_coupon`：过期、用尽、未满额。**无叠加、无互斥、无作用域（全店）**。
- 创建路径：`POST /v1/erp/shop/coupons`（管理员）。这已经是服务层 API，不是「只有 UI 直连 DB」——钩子的缺口是**规则种类**，不是「有没有 API」。
- 下单分摊：批次 B 已把折扣落到 `OrderItem.discount_cents`。新促销类型必须走同一条分摊，否则部分退款又会算错。

### 5.2 任务

| ID | 内容 | 预估 |
|---|---|---|
| C3-1 | 抽出 `services/shop_order/promo_engine.py`：输入（行净额、券、自动规则）→ 输出（行级 `discount_cents` + 拒绝原因）。现 `_coupon_discount` 迁入，行为零变化 | 2d |
| C3-2 | 规则表 `shop_promo_rules`：`kind`（threshold / step / bogo / bundle / flash / member）+ `payload` JSON + `stack_group` / `exclusive` / `starts_at` / `ends_at` / `priority` / `active` | 2d |
| C3-3 | 满减 / 阶梯 / 买赠 / 捆绑 / 限时 / 会员价 各一条求值器；金额一律整数分 | 6d |
| C3-4 | 叠加与互斥：同 `stack_group` 可叠，`exclusive=True` 与任何其他规则互斥；券与自动规则的优先级写死（自动先、券后），不留给调用方 | 2d |
| C3-5 | 🪝 **程序化 API**：`create_promo_rule` / `set_promo_active` 服务层函数 + ERP HTTP 薄封装。禁止 UI 直写表。创建记审计 | 2d |
| C3-6 | 下单接入：试算与下单走引擎；行级折扣继续写 `OrderItem.discount_cents`（B3 口径） | 2d |
| C3-7 | 资损测试：叠加上限、互斥、过期、并发用尽、折扣订单部分退（复用 B3 用例） | 2d |

> **C3 已交付**（2026-08-15）：`apply_promos` 已接入试算与真实下单；迁移 `0096` 建规则表；threshold/step/bogo/bundle/flash/member 六种求值器、priority、叠加/互斥、程序化创建/启停和行级分摊均已落地，回归见 `test_promo_engine.py`。

### 5.3 关键约定

- **促销是算钱，测试按批次 B 的资损标准。** 多给折扣 = 平台或商家垫钱。
- **会员价不在本批次做会员体系。** `kind=member` 的求值器读一个显式传入的 `member_tier`；没有会员主档时规则不命中。主档是批次 E。
- **买赠/捆绑的「赠品」必须是真实 SKU**，走库存扣减，不能只改展示价。库存不足则规则不命中，不超卖。
- **不改契约。** 若规则种类表达不出某种促销，记录，留给批次 F。

---

## 6. C4 · 商品模型：属性 / 捆绑 / 关系（10 人日）

slug 已在 C2。这里是剩下三块。

### 6.1 现状（实测）

- 规格：`Product.option_names` + `ProductVariant.options` JSON。这是销售规格（Size/Color），不是类目属性（材质/电压）。
- 无捆绑商品（一组 SKU 当一个可售单元）。
- 无商品关系（配件 / 替代 / 相关）。
- 标签 `Product.tags` 是运营合集，被当成穷版属性在用。

### 6.2 任务

| ID | 内容 | 预估 |
|---|---|---|
| C4-1 | 类目属性模板 `shop_attribute_defs (category_id, key, kind, required)` + 商品赋值 `product_attributes` | 3d |
| C4-2 | 捆绑：`product_kind=bundle` + `product_bundle_items (parent_id, child_id, qty)`；下单展开扣子件库存 | 4d |
| C4-3 | 关系：`product_relations (from_id, to_id, kind)`，`kind` ∈ `{accessory, substitute, related}`；详情页返回 | 2d |
| C4-4 | 测试：必填属性拦截、捆绑超卖、关系不跨租户 | 1d |

### 6.3 关键约定

- **捆绑不是促销买赠。** 买赠是 C3 规则（买 A 送 B）；捆绑是一个 SKU 里含多个子件。两者库存语义不同，不要合成一个模型。
- **下单必须展开捆绑。** `OrderItem` 仍一行对一个可售单元（捆绑本体），子件扣减记在库存流水备注里，避免把订单行模型打爆。拆单/补发是批次 D。
- 属性模板跟类目走，改类目属性**不回写**已上架商品（缺的属性在下次编辑时拦截）。

> **C4 已交付**（2026-08-15）：属性/捆绑/关系服务和 HTTP 入口已落地；真实下单通过 catalog 内部接口展开捆绑，父商品保留为订单行，子件库存原子扣减，缺货整单回滚；订单行通过迁移 `0098` 保存子件快照，取消/回补不会错误恢复父商品库存；详情模型接口和租户隔离测试已补齐。

---

## 7. C5 · 店铺装修（10 人日）

### 7.1 现状（实测）

- 后端 CMS 已能存站点、页面、导航、轮播。
- `/shopfront` 首页模块是代码写死的。CMS 内容没有驱动买家前台。
- 无主题、无模块 schema、无版本 A/B。

### 7.2 任务

| ID | 内容 | 预估 |
|---|---|---|
| C5-1 | 页面模块 JSON schema（hero / grid / collection / html），`ErpWebsitePage.content` 从 Markdown 升为模块列表；旧 Markdown 页当单一 `html` 模块兼容 | 3d |
| C5-2 | 主题 token（色/字体/圆角）挂在 `ErpWebsiteSite`；前台读取并落到 CSS 变量 | 2d |
| C5-3 | 落地页 = 已有 CMS 页 + 模块渲染，接到 `/shopfront` 路由 | 2d |
| C5-4 | 版本 A/B：同一 slug 两个 `published` 版本 + `traffic_pct`；命中写入 funnel `variant_id`（N1 已留列） | 2d |
| C5-5 | 测试：旧页兼容、主题缺省回落、A/B 分流稳定（同 session 不跳版本） | 1d |

### 7.3 关键约定

- **A/B 的 variant_id 必须进漏斗。** 否则实验做了等于没做。N1 已经把列留好了。
- **不要在本批次做可视化拖拽编辑器。** ERP 用 JSON/表单排模块够用；拖拽是产品糖，不是转化阻塞。
- 多站点数据隔离已有 `site_id`。C5 不碰「一租户多店作用域」——那是批次 D，改动面最大。

> **C5 已交付**（2026-08-15）：模块归一、主题 token、稳定 A/B 版本和 `/v1/shop/storefront/pages/{slug}` 已落地；`/pages/:handle` 前台优先消费 storefront 模块，旧 CMS 内容保留回落，typecheck/build 已验证。

---

## 8. C6 · 评价 UGC（8 人日）

### 8.1 现状（实测）

- 约束已正确：已购、已妥投、一行一评、先 `pending`。
- `ReviewIn` 无图片字段。前台 mock 有 `photos`，真 API 没有——接真数据后图评消失。
- 无评价邀请（妥投后沉默）。
- 无 Q&A 模型。

### 8.2 任务

| ID | 内容 | 预估 |
|---|---|---|
| C6-1 | `ProductReview.photos` JSON 列表（URL，最多 6）；上传走现有 object storage；审核前不公开 | 2d |
| C6-2 | 妥投 → 评价邀请：订单进入 `delivered` 时写 outbox `review.invited`（复用 B8）；邮件/站内通知能接就接，接不了至少落事件 | 2d |
| C6-3 | Q&A：`product_questions` + `product_answers`；问题公开需审核；回答分商家/买家 | 3d |
| C6-4 | 测试：未购不能评、图评审核前不可见、邀请只对 delivered 发一次 | 1d |

### 8.3 关键约定

- **保持「已购才能评」。** 不开放访客评、不开放非本单行评。
- **图片不进 `body`。** 独立列，方便审核与 SSR。
- Q&A 不是评价，不要塞进 `ProductReview`。

> **C6 已交付**（2026-08-15）：图评最多 6 张且审核前隐藏；妥投后按订单行幂等写入 `review.invited`；Q&A 回答从租户内问题记录推导商品归属，前端评价请求支持图片 URL。

---

## 9. C7 · SSR 缺口（6 人日）

### 9.1 现状（实测）

- Google 爬虫路径基本齐：`/product/{id}`、`/products`、`/category/{slug}`、`/shop/{slug}`、首页分爬虫/浏览器、sitemap、llms.txt、JSON-LD。
- 缺口（`phase1/backend-api-gaps.md`）：SPA 社交分享卡片（微信/Twitter 抓 `/shopfront` 运行时 meta）、非 Google 爬虫 UA。
- C2 会改商品 URL，C7 必须同步 `routes_seo.py` 的 canonical/sitemap/llms.txt，并核对前端 `public/robots.txt`、`sitemap.xml` 是否还在抢权威（commerce.md §4.3 点名要删）。

### 9.2 任务

| ID | 内容 | 预估 |
|---|---|---|
| C7-1 | 社交爬虫 UA 列表（Twitter/Facebook/WhatsApp/微信）走与 Google 相同的 SSR 首页/商品壳 | 2d |
| C7-2 | `/shopfront` 与 `/store` 的 document meta 改为服务端注入（标题/描述/og:image），不再等 React hydrate | 2d |
| C7-3 | 删除前端抢权的 `public/robots.txt` / `sitemap.xml`（若仍存在）；canonical 与 C2 slug 对齐 | 1d |
| C7-4 | 测试：社交 UA 返回含 og:title 的 HTML；浏览器 UA 仍是 SPA 壳 | 1d |

> **C7 已交付**（2026-08-15）：社交 UA（Twitter/Facebook/WhatsApp/微信）走与 Google 相同的 SSR 壳，未写入 `AI_CRAWLER_UAS`。浏览器仍是 SPA，但首包已注入 og 标签。shopfront `public/robots.txt` / `sitemap.xml` 已删，权威留在后端。

---

## 10. 🪝 Agent 钩子（批次 C 的 Definition of Done）

| 钩子 | 落在 | 完成标准 |
|---|---|---|
| **搜索词落表** | C0 | 每次有 `q` 的搜索落一行；零结果可查询；点击可回填 |
| **促销规则可程序化创建** | C3-5 | `create_promo_rule` / `set_promo_active` 是服务层函数，HTTP 只是薄封装；有测试证明不经 UI 也能建规则 |

批次 D 的「agent 服务账号」本批次**不提前做**。

---

## 11. 排期与依赖

```
C0（搜索词落表，前置，本周清零）
C2（slug）              ── 无依赖，可与 C0/C1 并行
C1（全文搜索）          ── 不依赖 C0，但 C0 必须先上线（数据不可追溯）
C3（促销引擎）          ── 无依赖；钱的路径，不要跟搜索抢同一周的注意力
C4（属性/捆绑/关系）    ── C4-2 捆绑扣库存依赖 C3-3 买赠语义分清
C6（UGC）               ── 邀请事件依赖 B8 outbox（已交付）
C5（装修）              ── A/B 依赖 N1 的 variant_id（已交付）
C7（SSR）               ── 依赖 C2 slug 落定后再改 canonical
```

### 周计划

| 周 | 内容 |
|---|---|
| **W1** | **C0 全部清零** · C2-1/C2-2 slug |
| **W2** | C1-1/C1-2 索引与 tsvector · C2-3/C2-4 |
| **W3** | C1-3/C1-4/C1-5 分面·同义词·零结果 |
| **W4** | C3-1/C3-2 引擎抽出 + 规则表 |
| **W5** | C3-3 六种求值器 |
| **W6** | C3-4/C3-5/C3-6/C3-7 叠加·API·下单·资损测试 |
| **W7** | C4 属性/捆绑/关系 |
| **W8** | C6 图评/邀请/Q&A |
| **W9** | C5 模块/主题/落地页/A/B |
| **W10** | C7 SSR 缺口 · 收口验收 · 批次 D 任务级细化 |

### 工作量

| 组 | 人日 |
|---|---|
| C0 搜索词落表 | 2 |
| C1 站内搜索 | 12 |
| C2 商品 slug | 5 |
| C3 促销引擎 | 18 |
| C4 商品模型 | 10 |
| C5 店铺装修 | 10 |
| C6 评价 UGC | 8 |
| C7 SSR 缺口 | 6 |
| 缓冲 | 5 |
| **合计** | **76** |

> 76 人日 / 10 周 = 每周 7.6 人日 → **约 1.5 人并行**。C0 与 C3 不可压缩。要压只能压 C5 可视化深度（模块 schema 留下、拖拽永不做）和 C1 多语言 tsvector。

---

## 12. 出口验收（全绿才进批次 D）

| # | 验收项 | 怎么验 |
|---|---|---|
| 1 | 🪝 搜索词落表 | 搜一次，`shop_search_queries` 有行；零结果 `results_count=0`；点一条结果 `clicked_product_id` 非空 |
| 2 | 搜索可用 | `q` 走 tsvector/trgm 而非全表 LIKE；有分面；零结果有兜底且仍记 0 |
| 3 | 商品 URL 可读 | 新建商品详情/sitemap/JSON-LD 用 slug；旧 id 链接 301 |
| 4 | 促销可程序化 | 不经 UI 调服务层函数能建满减规则并在下单生效 |
| 5 | 叠加互斥正确 | 互斥规则不能同单生效；折扣行级分摊后部分退不超退 |
| 6 | 捆绑不超卖 | 子件库存不足时下单 409 |
| 7 | 已购才能评 + 图评 | 未购 403；图片审核前详情 API 不返回 |
| 8 | 装修驱动前台 | CMS 模块变更反映到 `/shopfront`，不是只存在 ERP |
| 9 | 社交卡片 | Twitter/微信 UA 拿到 og:title，不必执行 JS |
| 10 | 边界 | `test_db_boundaries.py` 绿；新表在 `db_bindings` + RLS |

> **C 批次严格收口证据（2026-08-15）**：后端迁移、service client、促销、商品模型、UGC、storefront、搜索、漏斗和边界测试集通过；shopfront `typecheck` 与 `build:shopfront` 通过。C4 额外覆盖捆绑成功扣子件、空捆绑拒绝、子件不足整单回滚、订单行子件快照和回补；C5 额外覆盖 storefront HTTP 契约；C6 额外覆盖 Q&A HTTP 商品归属。

---

## 13. 风险

| 风险 | 缓解 |
|---|---|
| 把 `analytics_events.meta.query` 当成搜索词表 | C0 独立建表；看板继续读旧表 |
| `results_count=0` 与「未知」混用 | 未知用 `-1`，测试钉死 |
| LIKE → tsvector 改变排序，运营以为搜索坏了 | 先双跑对比日志，默认仍按 `created_at` 除非显式 `sort=relevance` |
| 促销引擎算错钱 | C3-7 资损测试；行级折扣走 B3 已有口径 |
| 捆绑与买赠模型混在一起 | C4-2 / C3-3 分表分语义，计划里写死 |
| 装修做成拖拽编辑器拖死工期 | C5 明确不做可视化编辑器 |
| 与并行引擎线冲突 | 同 batchB-plan §14：`backend/app/engine/**` 不动 |

---

## 14. 与并行引擎线的边界

沿用 batchB-plan §14：

| 文件 | 归属 |
|---|---|
| `backend/app/engine/**`、`backend/tests/test_engine_*.py` | 引擎线独占，批次 C 不动 |
| `services/shop_catalog/**`、`services/shop_order/**`、`webfront/apps/shopfront/**` | 批次 C 主场 |
| `services/shop_erp/api.py` | 只加促销/同义词/CMS 的薄封装，不拆文件（行数门禁是批次 D 的事，本批次不借题发挥） |

---

## 15. 明确不做（顺延）

| 项 | 去向 | 理由 |
|---|---|---|
| Meilisearch / Typesense | C 结束后视相关性 | 先用 PG 验证；独立服务是运维成本 |
| 20 语种 tsvector | 观察后再说 | JSON `names` 进生成列要锁表 |
| 会员主档 / 积分 | 批次 E | C3 会员价只读传入的 `member_tier` |
| 可视化拖拽装修 | 不做 / 产品糖 | 不阻塞转化 |
| 拆合单 / 改址改品 / 补发 | 批次 D | batchB-plan §15 已定 |
| Agent 服务账号 | 批次 D | 权限模型的事 |
| 开放 API + Webhook | 批次 D | SaaS 集成，不是转化 |
| US 州级税 | 批次 E | 与 batchB-plan §15 同一条 |

🔴 批次 C 若发现契约表达不了某类东西，**记录，不改**（batch0-plan §8）。
