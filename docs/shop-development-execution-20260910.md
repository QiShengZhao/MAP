# MAP Shop 开发执行记录（2026-09-10）

## 状态与边界

本记录只收口已实施的改动和已有验证证据，不将开发规划中的 T00-T17 整体标记为完成。它不构成生产发布、生产数据写入、真实付款、真实商家运营或登录态浏览器验收的声明。

当前由不同实施者并行完成，以下内容以代码、测试输出或对应实施者提供的结果为准；没有证据的项目保留为未验收。

## T15：活动与经营数据

本轮没有重建营销系统。代码核对确认 ERP 营销控制面已具备 Campaign/Variant 指标聚合、真实 delivery 状态、provider feedback 回执、事件去重和 scheduler tick：

- [marketing_api.py](../MAPstore/services/shop_erp/marketing_api.py) 提供 Campaign/Variant metrics、delivery、provider feedback、event 及 tick 路径。
- [marketing_models.py](../MAPstore/backend/domain/marketing_models.py) 持久化 Campaign、Delivery、Event、Consent 与 provider feedback receipt。
- 当前 README 的营销记录明确区分 queued、provider unavailable、sent/delivered、退信和投诉；排队量不被表述为发送成功。

这是对既有 T15 能力的复用和证据确认，不表示本轮新增活动功能、线上告警验证或新的商业指标基线已经完成。

## T16：文章到真实商品的导购闭环

已实施 Catalog-owned 的文章商品关联。文章编辑者只能保存已经服务端验证的 `商家 -> 商品 -> 精确 SKU` 身份；公开读取不复制价格或库存，而是每次根据当前事实重新投影。

| 能力 | 实际行为 | 证据 |
|---|---|---|
| 关联持久化 | `shop_blog_product_links` 以文章、商品和 SKU 唯一约束保存关联，`0195` 迁移下游接 `0194` | [模型](../MAPstore/backend/domain/content_product_models.py)、[迁移](../backend/alembic/versions/20260910_0195_content_product_links.py) |
| 运营端校验 | 拒绝非营业商家、非该商家商品、停用/错误 SKU 和重复关联 | [内容关联 API](../MAPstore/services/shop_catalog/content_products_api.py) |
| 买家端事实投影 | `GET /v1/shop/blog/{slug}/products` 重查有效商家、商品、SKU、库存与市场定价；下架/停业/缺货显示不可用而不伪造可售 | [内容关联 API](../MAPstore/services/shop_catalog/content_products_api.py) |
| 连续保存与并发边界 | 替换前锁定文章行，删除旧关联后 flush 再插入；同一关联连续保存不会因 ORM INSERT/DELETE 排序触发唯一键冲突 | [内容关联 API](../MAPstore/services/shop_catalog/content_products_api.py) |
| 精确 SKU 事实 | 关联了 SKU 时，公开 `price_cents`、`stock` 与 `in_stock` 使用该 SKU 的市场定价和库存；不会借用同商品其他 SKU 的最低价格或可售状态 | [内容关联 API](../MAPstore/services/shop_catalog/content_products_api.py) |
| 跨商家授权范围 | 商品、SKU、评分及区域价/汇率定价都在 `public_catalog_scope` 内完成；本地 scope guard 回归断言定价不能在授权 scope 退出后执行 | [内容关联 API](../MAPstore/services/shop_catalog/content_products_api.py)、[测试](../backend/tests/test_shop_content.py) |
| ERP 编辑 | 博客编辑器可读写关联的商家、商品与可选精确 SKU ID | [CommerceBlogPage.tsx](../MAPstore/webfront/apps/erp/src/pages/CommerceBlogPage.tsx) |
| 前台导购 | 文章页独立商品橱窗链接到正确商品、店铺和 SKU；不可用项目没有可购买按钮 | [blog-product-shelf.tsx](../MAPstore/webfront/apps/shopfront/src/components/blog-product-shelf.tsx)、[content.tsx](../MAPstore/webfront/apps/shopfront/src/pages/content.tsx) |
| 拆库归属 | split bootstrap 显式导入关联模型；表归属由主线程登记为 Catalog | [split_databases.py](../backend/scripts/split_databases.py) |

本轮本地验证：

```text
/tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q -o addopts='' \
  backend/tests/test_shop_content.py::test_blog_product_links_validate_exact_sku_and_reflect_live_stock \
  backend/tests/test_platform_commerce_contract.py

5 passed in 25.66s
```

该测试通过 `shop-catalog` ASGI 服务入口请求内部运营路径和公开买家路径，覆盖 router 挂载、关联写入、相同关联连续替换、商家/SKU 拒绝、关联 SKU 可售到缺货而同商品其他 SKU 仍有货、精确 SKU 定价，以及区域定价仍在授权 scope 内的断言，并覆盖平台转发契约。它不代表生产数据库迁移、生产商家目录、生产 PostgreSQL RLS、真实目的地报价或真实下单归因已经验证。

## 并行实施证据

以下为当前团队已报告的本地验证结果，未扩展为生产声明：

| 范围 | 当前证据 |
|---|---|
| Fermat Catalog/Offer | 原有本地验证 `13 passed`；随后以用户态嵌入式 PostgreSQL 运行 `test_marketplace_offers_migration.py` 得到 `4 passed`，包括此前跳过的 curator isolation 与 governance audit `FORCE RLS` 两项 PostgreSQL RLS 覆盖。该实例仅 loopback 隔离运行，不是生产数据库 |
| Shopfront | typecheck 与 build 通过 |
| 主线程 Gateway | `20 passed` |
| 主线程前端契约 | pending/order contracts 通过 |
| Shopfront 真实发现浏览器验收 | `SHOP_UI_BASE=http://127.0.0.1:5189/store/ MAP_PLAYWRIGHT_MODULE=/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright node MAPstore/webfront/scripts/verify-shop-real-discovery.mjs` 通过：generated asset、真实目录 API、桌面/移动/RTL overflow 与 runtime；证据位于 `/tmp/map-shop-real-discovery` |
| Curie storefront 发布 | `python -m pytest backend/tests/test_storefront_publishing.py backend/tests/test_storefront_theme.py backend/tests/test_erp_storefront_client.py backend/tests/test_commerce_schema_release.py -q`：`31 passed`；覆盖创建、草稿冻结、排期、条件恢复、时区、HTML frame/token、RPC 与 schema。随后在独立本地临时 `map_storefront_erp_0193` PostgreSQL 库执行 `commerce_schema_release apply-and-verify --target erp`，`86` owned tables 与 `86` tenant-RLS tables 均通过；低权限 `erp_runtime` 为 non-super/non-bypass，draft 表 `FORCE RLS`、policy、CRUD grants 均存在，无 context 为 `0` 行、tenant A/B 各 `1` 行、A 写 B 被拒绝、service context 为 `2` 行。该验证不是生产数据库 |
| 主线程合并回归 | `PYTHONPATH=backend:. envpython -m pytest -q --no-cov` 覆盖 `seo_service_boundary`、storefront publishing/theme、ERP storefront client、commerce schema release、shop marketplace、marketplace offers/迁移、内容精确 SKU case 和 platform commerce contract，退出码 `0`、无失败。本次未传 PostgreSQL URL，因此有 `2 skip`；对应 curator isolation 与 governance audit `FORCE RLS` 已由 Fermat 的独立 loopback PostgreSQL `4 passed` 覆盖 |
| Lovelace 退款安全 | `test_refund_money_safety.py` 为 `29/29 passed`；RMA/确认收货与买家退款余额新增回归为 `2/2 passed`；shopfront typecheck 通过。测试 fixture 的 scoped ERP `get_db` override 已修复，旧 Platform 写路径明确 `403`，合法退款经 internal token 与卖家 tenant scope 的 ERP RPC 验证，没有弱化门禁 |
| Galileo 装修浏览器收口 | 真实 merchant 登录、首次创建、路由直达、两次保存 `PUT` 竞态后 reload 保留最终输入、两次 publish `200`、restore `200`、双页 `PUT 200/409` 后加载服务端恢复、iframe 实际渲染精确 hero 文本 `Acceptance iframe hero`、schedule `200` 且带 `restore_schedule_id` 均通过。最终绑定为 `preview shop_slug=local-storefront`；iframe 实际 `GET /v1/shop/products?shop=local-storefront&limit=8&lang=zh-CN` 返回 `200`、`products: []`、`fallback: false`，无他商家请求或 `no public shop binding`。仅 Platform seed，无 Catalog mirror。脚本为 `backend/tests/storefront_local_playwright_closeout.cjs`、`storefront_local_playwright_save_race.cjs`、`storefront_local_playwright_acceptance.cjs` 及本地 harness；截图为 `/private/tmp/map-storefront-preview-rendered-in-erp.png`、`/private/tmp/map-storefront-conflict-resolved.png`、`/private/tmp/map-storefront-grid-bound.png` |
| 最终前端构建 | ERP 与 shopfront typecheck、build 全部通过 |

## 本轮范围收口与证据边界

- 本轮开发范围已完成本地闭环；这不是 T00-T17 全部完成声明。
- 排期浏览器场景仅验证保存 `2030` 时间，不表示真实时间 worker 触发；worker 发布与条件恢复的证据仍是 Curie 既有 `31 passed` 后端回归。
- 退款工程范围无已知阻塞；上述测试不代表生产退款、真实扣款或生产余额已验收。
- 主线程合并回归是指定商城测试集合，不是全仓测试通过声明。
- 未记录生产部署、生产数据库迁移、生产数据写入、真实支付或真实商家操作。
- 所有临时 harness、ERP dev 服务与本轮临时 PostgreSQL 已停止/清理；截图和脚本所述验收证据保留。
- 后台隔离登录 analytics 在 SQLite 缺少 `metric_specs` 时产生日志；这是验收环境限制，不属于已验证的 storefront 路径，未被隐藏或当作 storefront 通过证据。
- 本记录的本地 ASGI/契约测试不能代替浏览器对真实 API、登录态和端到端订单路径的验收。
