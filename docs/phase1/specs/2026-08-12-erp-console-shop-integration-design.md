# ERP / 管理端 / Shop 三端打通与缺口补齐设计

- 日期：2026-08-12
- 范围：ERP（`services/shop_erp` + `webfront/apps/erp`）、平台管理端（`webfront/apps/console` + `backend/app/api/routes_platform*.py`）、商城前台（`services/shop_catalog` + `webfront/apps/shopfront`）
- 目标：三端数据链路打通，补齐商品上架、多语言、内容运营、库存回流等缺口

## 背景盘点（已完成）

三端盘点报告（来源：代码审计，2026-08-12）：

### A. 商品上架链路（ERP → shop）
| 严重度 | Gap |
|---|---|
| 高 | 创建商品"即建即上架"（`services/shop_erp/api.py:989` 硬编码 `active=True`），0 元/无图/无分类商品直接进前台在售列表 |
| 高 | 商品变更零缓存失效/零事件：改价、下架后前台列表最长 60s 展示旧数据（`services/shop_catalog/api.py:37` TTL 缓存无失效机制，商品域事件缺失） |
| 高 | 下单库存不回写 ERP 仓库（`ErpInventory`/流水）：补货建议、在途、报表低估销量；调拨可转移已下单预留库存 |
| 中 | ERP 更新接口直写 `stock` 绕过原子库存系统，并发丢更新 |
| 中 | 多语言文案只能靠 AI 刊登任务写，人工无法维护（编辑接口无 `names/descriptions` 字段，表单无多语输入） |
| 中 | 外部渠道发布（amazon/temu/1688）凭据缺失时静默失败却标记任务完成 |
| 中 | `shop_erp` 未绑定分库，启用垂直分库即上架链路断开（架构隐患） |

### B. 管理端 console → shop
| 严重度 | Gap |
|---|---|
| 高 | 后端 `/v1/platform/products`（商品/分类/订单/优惠券/博客 CRUD）已齐全，console 完全未接入（API client 方法都没定义） |
| 高 | 门禁错位：console 只查租户角色 `isAdmin`（`webfront/apps/console/src/App.tsx:50`），后端要求 `padm`（`backend/app/api/deps.py:119`） |
| 高 | banner/公告/CMS 页面实体三端全缺，平台前台无法内容运营 |
| 中 | 平台 GMV 仪表盘、商家经营下钻有后端接口（`/v1/platform/overview`）但无页面 |
| 中 | 分类/博客有写接口无管理 UI |
| 低 | 提现失败态无 UI 反馈；店铺拒绝即删行无历史 |

### C. 多语言 i18n
| 严重度 | Gap |
|---|---|
| 高 | UI 切语言后商品文案不跟随：shopfront 所有数据请求不带 `lang`（`client.ts` 全链路），服务端已就绪多语能力未被使用 |
| 高 | 语种码矩阵不一致：ERP 生成 `pt-BR/ms/he/zh-Hant`，前台识别 `pt/hi/sv/zh-TW` → AI 生成内容大量死数据 |
| 高 | 分类（`ShopCategory`）无多语言字段，导航永远单语 |
| 高 | 店铺（`SellerShop`）无多语言字段，且前台无店铺独立页 |
| 中 | SEO 元数据不随语言（`og:locale` 硬编码 zh_CN、无 hreflang） |
| 中 | ERP 商品编辑无多语校对入口；WebsiteI18n 只写不读（孤岛） |

## 阶段 1：三端主干打通

### 1.1 语言跟随（I1）

**前端 `webfront/apps/shopfront/src/api/client.ts`**
- `req()` 注入 `Accept-Language` 头，值为当前 UI 语言（localStorage `mapshop_lang`，i18n 模块同一来源）
- `getCategories` / `getProducts` / `getProduct` / `getBlogPosts` / `getCollection` / `getWishlist` 全部显式传 `lang` 参数
- `api/hooks.ts` 中 mock 演示路径同步带 lang

**SEO 随语言（I7 前半）**
- `seo/site.ts`：title/description 改 i18n 键（每语言可本地化）
- `seo/useSeo.ts`：`og:locale` 使用当前 lang

### 1.2 语种码统一（I2）

- 规范语种清单 = shopfront LANGS（20 语），新增 `ms`、`he` 两个语言：
  - `i18n/ms.ts`、`i18n/he.ts` 新字典文件，先以 en 兜底（RTL 集合已含 `he`）
- ERP `webfront/apps/erp/src/pages/ListingPage.tsx` 语种清单改为与 shopfront LANGS 完全一致（去 `pt-BR` 用 `pt`、保留 `ms`/`he`、去 `zh-Hant` 用 `zh-TW`）
- 后端 `services/shop_common.py` 增加 `LOCALE_ALIASES`：`{"zh-Hant": "zh-TW", "pt-BR": "pt"}`
- `services/shop_catalog/api.py` `_localized()` 候选序列扩展：`lang` → 别名展开 → `lang.split("-")[0]` → `en`，存量死数据自动可命中
- `services/shop_erp/api.py` 站点 i18n 的 `zh-Hant` 写入处（约 4738 行）改用 `zh-TW`

### 1.3 上架校验（G1）

**`services/shop_erp/api.py`**
- `POST /v1/erp/products`（约 981 行）：`active=True` 时强制 `price_cents > 0`、`category_id` 非空，违反返回 422 明确错误；图片缺失仅警告
- `batch` 的 `activate` 动作同样校验（逐条失败不影响其他条）
- `ProductCreate` 允许 `active=False`（草稿）

**`backend/app/api/routes_platform.py`**
- `_validate_product_compliance` 增加同一条上架校验（价格 > 0、分类非空）

**ERP 前端 `webfront/apps/erp/src/pages/ProductsPage.tsx`**
- 创建表单：分类必选提示、价格 > 0 校验提示；增加"保存草稿 / 直接上架"选项

### 1.4 缓存失效 + 商品事件（G2 / M1）

**`backend/app/infra/simple_cache.py`**
- 增加 `invalidate_prefix(prefix)`：Redis 端 `keys map:cache:{prefix}*` + `delete`；内存端按前缀清理

**`services/shop_erp/api.py`**
- 所有商品写路径成功后（create / update / batch / import / delete / listing publish / unpublish）：
  1. `enqueue_event` 发 `product.created` / `product.updated` / `product.activated` / `product.deactivated` / `product.deleted` 域事件（outbox，供审计/未来消费者）
  2. 调 `invalidate_prefix("cat:list:" + tenant)` 与 `invalidate_prefix("cat:tree:")`（同仓共享 Redis，定向删除即时生效；内存后端进程内失效）

### 1.5 管理端门禁修复（P1）

- `webfront/apps/console/src/App.tsx`：入口门禁改为 `if (!isPlatformAdmin) return <NoAdminNotice />`（AuthProvider 已提供 `isPlatformAdmin`，来源于 JWT `padm` 声明）
- `NoAdminNotice` 文案调整为平台管理员提示

### 1.6 console 接入平台商城运营（P2）

**`webfront/packages/shared/src/api/endpoints.ts`** `adminApi` 补全 client 方法：
- products：list / get / create / update / delete / batch
- categories：list / create / update / delete
- orders：list / detail
- coupons：list / create / update / delete
- blog：list / get / create / update / delete

**console 新增「商城运营」导航组 + 页面**（复用 console 现有设计令牌与 UI 组件模式）：
- `pages/CommerceProductsPage.tsx`：商品列表（搜索/筛选/分页）、创建/编辑抽屉（名称/描述/多语言 names/descriptions/图片 URL/价格/库存/分类/规格/上下架开关）、删除
- `pages/CommerceCategoriesPage.tsx`：分类管理（两级树 + 多语言输入）
- `pages/CommerceOrdersPage.tsx`：订单列表（状态筛选）
- `pages/CommerceCouponsPage.tsx`：优惠券管理
- `pages/CommerceBlogPage.tsx`：博客文章管理（多语言 titles/excerpts/bodies）

`App.tsx` 注册路由；`Layout.tsx` 导航增加「商城运营」分组。

## 阶段 2：库存与多语管理闭环

### 2.1 下单库存回流 ERP（G3）

**`services/shop_order/api.py`**
- 下单事务内（约 614-622 行原子扣减主档后）：同步扣减 `ErpInventory`（默认仓，无则按主档继承建仓）+ 写 `ErpStockMovement`（type=`order`，reason=订单扣减，ref_id=order 行 id），与订单同一事务提交
- `_restock_order`（约 770-783 行，退款/取消）反向回流 `ErpInventory` + 写 `ErpStockMovement`（type=`restock`）

**`services/shop_erp/api.py`**
- 调拨（约 1819-1849 行）加"不可转移已预留"校验：`转出数量 <= (源仓库存 - 源仓预留)`

效果：ERP `sales_30d`、在途、补货建议、库存报表立即反映真实销量。

### 2.2 stock 直写改原子（G4）

**`services/shop_erp/api.py`**
- `create_product`（约 981 行）：初始库存经 `atomic_adjust_stock` 建仓+流水
- `update_product`（约 1123 行）：body 含 `stock` 时改走 `atomic_adjust_stock`（delta），不再 `setattr` 直写；其余字段照旧

### 2.3 人工多语编辑（G6）

**`services/shop_erp/api.py`**
- `ProductUpdate` 增加 `names` / `descriptions` 字段（dict）
- `update_product` 对 names/descriptions 做合并写（浅合并，不覆盖未提交语种）
- `get_product` 已返回 names，补充返回 descriptions

**`webfront/apps/erp/src/pages/ProductsPage.tsx`**
- 编辑表单增加"多语言"折叠区/标签页：每语言 title/description 输入（语言清单 = 阶段 1.2 统一常量），仅展示已填语种 + 添加入口
- 创建表单增加图片 URL 输入与多语言输入（可选展开）

### 2.4 分类多语言（I3）

- `backend/app/domain/models.py` `ShopCategory` 增加 `names` JSON 列（默认 `dict`），alembic 迁移
- `services/shop_catalog/api.py` `list_categories` 增加 `lang` 参数，`node()` 输出 `_localized(names, lang, name)`
- `backend/app/api/routes_platform.py` `CategoryIn` 增加 `names`；console `CommerceCategoriesPage` 多语言输入
- ERP 分类相关（shop_erp categories 用 ShopCategory）同步支持 names

### 2.5 店铺多语言 + 店铺页（I4）

- `backend/app/domain/models.py` `SellerShop` 增加 `names` JSON（店铺名多语）
- `services/shop_erp/api.py`：`shop-apply` / `shop-profile` 请求字段增加 `store_names`（dict，写入模型 `names` 列，作为 API 面字段名；模型列名统一为 `names`）
- `services/shop_catalog/api.py` `/v1/shop/shops/{slug}` 输出本地化店名/描述
- `webfront/apps/shopfront` 新增 `/shop/:slug` 店铺页（路由 + 懒加载）：店铺简介（多语）+ 该店商品列表（复用列表卡片组件）
- ERP `WebsitePage.tsx` 店铺资料表单增加多语言输入

### 2.6 SEO 多语言（I7 后半）

- `backend/app/api/routes_seo.py` 商品/分类/店铺 SSR 页：title/description 按 `lang` 参数走 `_localized`；输出 hreflang 交替链接（en/zh-CN/zh-TW/ja/ko/de/fr/es/pt/it/nl/ru/pl/sv/tr/ar/th/vi/id/ms/he/hi）

### 2.7 WebsiteI18n 定位（B4）

- 语种码修正：`services/shop_erp/api.py` 站点 i18n 的 `zh-Hant` → `zh-TW`
- 文档记录：`ErpWebsiteI18n` 消费方为商家独立站点（amazon/temu 渠道站），平台前台内容消费走阶段 3.1 CMS 实体；不强行接入平台前台

## 阶段 3：内容运营 + 平台数据面

### 3.1 内容实体（banner / 公告 / CMS 页面）

**数据模型** `backend/app/domain/models.py` 新增 `PlatformContent`：
- id、tenant_id、content_type（`banner` / `announcement` / `cms_page`）、handle（唯一 slug）
- titles / bodies JSON 多语字段
- image_url、link_url、sort_order、active
- start_at / end_at（可空，生效窗口）、created_at / updated_at
- alembic 迁移

**平台管理 API** `backend/app/api/routes_platform.py`：
- `GET/POST /v1/platform/content`，`PUT/DELETE /v1/platform/content/{id}`（padm 保护）
- `GET /v1/platform/content?type=&active=` 筛选

**前台只读 API** `services/shop_catalog/api.py`：
- `GET /v1/shop/content?type=&lang=` 返回 active 且在生效窗口内的内容（走 `_cached`，键含 type+lang；失效同 1.4 前缀）

**shopfront 渲染**：
- 顶部公告条组件（type=announcement，最高 sort_order 一条）
- 首页 banner 轮播（type=banner，多图）
- `/pages/:handle` CMS 页面路由（title + body 段落渲染）

**console**：`pages/CommerceContentPage.tsx` 内容管理（类型/多语言/图链/排序/开关/时间窗）

### 3.2 平台仪表盘（P5）

- `webfront/apps/console/src/pages/DashboardPage.tsx` 增加「平台经营」区块：
  - 数字卡：平台 GMV、订单数、低库存商品数、活跃商家数
  - 商家排行（按 GMV 前 N）
  - 7 日 GMV/订单趋势（简单折线/柱状，无第三方图表库则用纯 CSS 条形）
- 数据源：`/v1/platform/overview`（backend 已实现，`routes_platform.py:41-192`）

### 3.3 外部渠道发布失败可见（G7）

- `services/shop_erp/api.py` distribution 审批（约 744-772 行）：非 self 渠道 `publish_product` 失败 → 对应 run 标记 `failed` 且 error 可读，不再静默 completed
- `services/shop_erp/connectors/__init__.py`：缺凭据的连接器提前抛业务错误（而非运行期静默 no-op）
- `webfront/apps/erp` 相关页面（AgentPage/ListingPage）展示错误信息

### 3.4 分库绑定（G5）

- `services/shop_erp/api.py` 默认 `get_db` 改 `get_db_for(CATALOG)`（与 shop_catalog/shop_order 一致）
- outbox 表绑定随 ERP 事务迁移（`backend/app/infra/db_bindings.py` 中 erp 相关表注册调整，含文档说明）
- 单库默认部署行为不变；启用分库后 ERP 商品链路不再断链

### 3.5 小修（P7 / P8）

- `webfront/apps/console/src/pages/PayoutsPage.tsx`：状态映射补 `failed`；结算审核抽屉增加刷新/轮询提示
- `backend/app/api/routes_platform.py` 店铺拒绝（约 1914 行）：改为软删/标记 `rejected` 状态，保留审核历史；`ShopsPage` 状态筛选补 rejected

## 验收标准

### 阶段 1
1. shopfront 切换语言后，商品名称/描述/分类跟随变化（无需刷新，接口带 lang）
2. ERP 生成 pt-BR/zh-Hant 旧数据在前台 pt/zh-TW 界面可命中；pt/ms/he/hi/sv 均可选
3. ERP 创建商品：0 元或无分类无法上架（422 明确报错）；可存草稿
4. ERP 改价/下架后前台列表 10 秒内反映（无 60s 陈旧期）
5. console 仅平台管理员（padm）可进；平台管理员可登录 console 管理平台自营店商品（创建/编辑/上下架/多语言）

### 阶段 2
6. 下单后 ERP 库存报表/在途/补货建议即时反映销量；退款/取消回补
7. 调拨不可转移已预留库存
8. ERP 商品编辑表单可人工修改任语种标题/描述；创建表单可传图片与多语
9. 分类/店铺名在前台按语言本地化；`/shop/:slug` 店铺页可访问且多语
10. SEO 页面标题/描述随语言，输出 hreflang

### 阶段 3
11. console 可发布 banner/公告/CMS 页；前台首页展示公告条与 banner，`/pages/:handle` 可访问
12. console 平台经营仪表盘展示 GMV/订单/趋势/商家排行
13. 外部渠道发布失败在 ERP 任务里可见（不再静默成功）
14. `CATALOG_DATABASE_URL` 配置后 ERP 商品链路仍通（分库场景）
15. 提现失败态可区分；店铺拒绝记录可查

## 交付顺序

按阶段 1 → 2 → 3 依次实施；每阶段完成后跑后端测试（pytest）与前端构建（tsc/vite build）验证，再进入下一阶段。
