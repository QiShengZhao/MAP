# MAP 项目长期记忆

## 出海平台业务定位（2026-08-09 确认修正）
- **定位：Shopify 式多商家 B2B 平台**（多商家各自开店上架、买家跨店采购的 SaaS 平台），**不是对标米思米/怡合达**（此前云端记忆有误，已由用户明确纠正）
- 三端架构对应 Shopify：平台管理端（console /admin/）≈ Shopify Admin；卖家管理端（ERP /erp）≈ 商家后台；买家端（/shopfront/）≈ Storefront
- 当前差距：商品主档仍在**平台租户**（自营），要达到 Shopify 式多商家需将商品归属迁到各商家租户、前台按店铺隔离

## 项目结构（2026-08-06 拆分后）
- `backend/` 总后端：app（FastAPI）+ alembic + browser + deploy + flink + sandbox + scripts + sidecar + tests + requirements + alembic.ini + pytest.ini
- `agent/` 智能体独立微服务：main.py（入口）+ runtime/{agents,state,tools}.py + memory/ + skills/，`agent/__init__.py` 为对外能力入口
- `services/` 电商微服务：shop_common.py（共享辅助）+ shop_catalog/ + shop_order/ + shop_support/，各自 main.py + api.py + requirements.txt；通用镜像 services/Dockerfile.microservice
- `client/` 客户端：desktop/（Tauri 壳）
- `webfront/` Web 前端：apps/{client,console} + packages/shared（npm workspaces）
- 根目录保留：docker-compose.yml、Dockerfile、.github/、README.md、.env*、docs/

## 微服务边界（重要）
- **前台 /v1/shop/\***：catalog（products/categories/reviews/images）、order（orders/coupons/quote/zones/returns/addresses/guest）已迁入 services/ 微服务
- **/v1/support/\***：已迁入 services/shop_support/
- **管理端 /v1/platform/\*** 电商端点：仍留在 backend（平台管理面，依赖 padm 鉴权）——前后台分离边界
- **backend/app/main.py 聚合微服务路由**：单进程部署时兼容；独立部署时各微服务进程承载
- **共享层**：app.domain.models / app.infra / app.config / app.platform_services（shop_tax/shop_rma/stripe_shop/shop_mail/waffo 留在 backend）供微服务引用

## SEO 约定（2026-08-07 新增）
- **站点级页面归 backend**（非 /v1/shop API 域）：`app/api/routes_seo.py` 提供 `/sitemap.xml`（动态，商品页+核心页，lastmod=updated_at）、`/product/{id}`（SSR 商品页）、`/products`（SSR 列表页）、`/shopfront/` `/site/`（静态首页 JSON-LD 注入）
- **商品页必须走 SSR**：shopfront 是 hash 路由 SPA（`#/product/{id}` 弹窗），爬虫无法索引 → `/product/{id}` 服务端渲染独立 title(≤60)/description(≤160)/canonical/og/JSON-LD Product
- **JSON-LD 四类 Schema**：Organization（全站，sameAs 仅当 SEO_SOCIAL_LINKS 配置非空）、Product（sku=商品 id、brand=MAP Shop、aggregateRating 仅 published 评价、hasVariant 用 active 变体）、ItemList（/products 与 /category/{slug} 页）、BreadcrumbList（全站：Home>All Products>商品）。**无真实数据的字段（gtin/mpn）一律省略**，静态首页注入用 `<!--SEO_JSON_LD-->` 占位符
- **性能（AI 爬虫）**：`app/infra/simple_cache.py` 进程内 TTL 缓存（60s，多实例可换 Redis）；routes_seo 全部查询缓存；`/shopfront/` 按 UA 分流（`_is_bot()` 识别 GPTBot/ClaudeBot/Googlebot 等 14 种 → SSR 完整首页，浏览器 → SPA）；`/category/{slug}` 分类 SSR 页（复用 catalog._category_subtree_ids）；商品页主图 eager+fetchpriority=high，网格图 lazy；shopfront 的 console.css 异步加载（media=print onload）
- **robots.txt**：`app/static/robots.txt`，显式放行 AI 爬虫（GPTBot/OAI-SearchBot/ClaudeBot/PerplexityBot/Google-Extended 等），Sitemap 相对路径
- **内容结构（第八批，AI 提取效率）**：`/product/{id}` SSR 页含三大模块——TL;DR（结论先行，`class="tldr"`+真实字段：名称/分类/价格/重量/库存+描述前150字）、Key Specs（`<table class="specs">` 仅真实字段，无值省略）、FAQ（7 条真实店铺政策，`<details class="faq-item" itemscope itemtype=Question>` + FAQPage JSON-LD）；内链描述性锚文本（Home→分类→商品≤3 点击，`More {cat} products`/`2026 Best {cat} Buying Guide`/`Compare with {related}`）；`/guides/{category_slug}` 购买指南页（数据驱动对比表 + Top Picks + FAQPage，按 verified rating 降序再价格升序），sitemap 同步收录
- **llms.txt（第九批，AI 纯文本摘要）**：`GET /llms.txt` 动态路由（非静态文件），`text/plain; charset=utf-8`，五段纯文本结构（站名简介/品牌100-150字/分类列表/Top10商品/内容页），从 DB 实时生成 + 60s 缓存 + PUBLIC_BASE_URL 绝对链接，**上架新品/发指南自动更新无需手维护**；仅列真实存在的分类/商品/指南/内容页（无 About/Help 独立路由则不编造，FAQ 以商品页区块说明替代）；评分用 `func.avg`+`count` 仅 `status="published"`；仓库根 `llms.example.txt` 为种子数据渲染的示例
- **AI 爬虫监控埋点（第十批）**：`app/infra/ai_crawler.py` 为单一事实源——`AI_CRAWLER_UAS`(14 种) + `detect_ai_crawler(ua)`(返回爬虫名/最长匹配优先) + `AICrawlerMiddleware`(Starlette 中间件：标记 `request.state.is_ai_crawler`/`ai_crawler_name`、命中加响应头 `X-AI-Crawler-Detected: true`、记访问日志 路径/方法/状态码/耗时、GA 配置时火忘式上报)；routes_seo 的 `_is_bot` 复用 `detect_ai_crawler`（删除原 `_BOT_UA` 内联）；main.py `app.add_middleware(AICrawlerMiddleware)` 注册于 CORS 后；GA 用 **GA4 Measurement Protocol 服务端上报**（爬虫不执行 JS，gtag 仅对真人流量有效），需配置 `GA_MEASUREMENT_ID`+`GA_API_SECRET`（空默认仅记日志+响应头）
- **商品模型字段注意**：Product 用 `stock`(int) 判断库存（无 in_stock bool）；多语言用 `names`/`descriptions` JSON（en/zh 优先）；Tenant 配置字段是 `settings` 非 config；评价表 `ProductReview`（status=published 才计入）
- **pytest 单文件测试坑**：若 fixture 用模块级共享 engine 不 dispose，pytest 收尾会挂起 → fixture 自建 engine 并 `engine.dispose()`

## 运行约定（关键！）
- **后端代码必须在 `backend/` 目录下运行**（`cd backend`）
- agent 包在根目录，运行 backend 代码需让 Python 找到 agent：
  - 本地：`PYTHONPATH=..`（相对路径，仅对 ignore_environment=0 的 Python 生效）
  - pytest：pytest.ini 已配 `pythonpath = . ..`，无需手动设置
  - Docker：Dockerfile 已配 `ENV PYTHONPATH=/srv/backend:/srv`
- 本地开发：`cd backend && PYTHONPATH=.. uvicorn app.main:app --reload`
- 迁移：`cd backend && alembic upgrade head`（迁移脚本只依赖 app.infra.db / app.domain.models，无需 agent 路径）

## 本机环境注意事项
- `.venv-test` 基于 AIDI Python（C:\Users\Public\Applications\AIDI_3.3.0_stable_20250606），以 `ignore_environment=1` 运行 → **命令行 PYTHONPATH 环境变量不生效**（pytest 通过 pytest.ini 配置仍正常）
- `app/runtime/sandbox_local.py` 使用 `resource`（Unix 模块），Windows 本机无法导入该模块，测试需排除 `test_sandbox_local.py`；Linux/CI/Docker 正常

## 测试
- 533 项测试全绿（Windows 排除 test_sandbox_local.py）
- alembic 28 个迁移（0001→0028）在 sqlite+aiosqlite 下完整执行验证通过
- app.main 可完整加载，191 条路由
