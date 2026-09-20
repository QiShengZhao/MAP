# T12 Shopfront postfix risk review（2026-09-12）

## 结论

Shopfront 现在对服务端 quote identity、费用事实和订单费用快照采用 fail-closed 契约：只有 64 位服务端 `quote_id`、币种一致、shipping 已知，且 tax/duty/brokerage 都是带来源和币种的 `confirmed` 数字费用时，结账按钮才可用；显式 brokerage `0` 与非 `0` 都是有效的已确认费用，`not_quoted` 不会被格式化成零。

本次收口同时包含 Shopfront、真实浏览器 runner、Order/Catalog quote snapshot 实现及 `0207` migration（`0206 -> 0207`）。此前报告中的 `not_quoted` fixture 结论属于历史基线；最终隔离真实服务已配置并验证 confirmed brokerage `0`、confirmed brokerage 非 `0` 和独立 `not_quoted` fail-closed 路径。

## 三个 finding 与修复设计

### F1：商品页把 brokerage 状态写死为未报价

此前 PDP 的 `DeliveryEstimate` 无论服务端状态如何都渲染“Brokerage is not quoted”，会把将来真实的 confirmed `0` 或 confirmed 非 `0` 覆盖成错误说明。

修复：`shopping.tsx` 读取真实 `brokerage.status/amount_cents/source/currency`；confirmed 且金额为整数（包括 `0`）时展示金额和 `data-charge-*` 元数据，其余状态保持明确的未报价文案。checkout 同样输出费用状态元数据，并继续隐藏未完成报价的总额。

### F2：前端 quote identity 与费用事实缺少运行前契约

此前 TypeScript 类型存在，但 malformed/client-created quote id 仍可能只在服务端才被拒绝；费用事实的 `status/source/currency/amount` 形状也没有 Shopfront 专属契约覆盖。

修复：新增 `hasServerQuoteId`、`isChargeFact` 和严格的 confirmed fee predicate；checkout 在 submit 前使用服务端 64 位 hex id，PDP/cart/checkout 对 confirmed、`not_quoted`、unknown 和缺失字段均 fail-closed。新增 `t12-landed-cost.contract.mjs` 覆盖 confirmed brokerage `0`、confirmed 非 `0`、`not_quoted`、缺失来源/币种、订单快照字段和 legacy `dduDisclosure` 禁用。

### F3：原真实 runner 的覆盖声明超过真实 fixture 能力

原 runner 的 24 项检查属于收口前基线；本轮 runner 已扩展为 31 项检查，并通过隔离真实 authority 覆盖成功下单、confirmed brokerage `0/非 0`、税规变更和 bundle 变更。历史基线不能替代最终 evidence，但不再代表当前实现状态。

修复：runner 保留动态 loopback 端口、真实隔离服务、系统 Chrome、可写临时 profile、`--strictPort`、环境可替换 Playwright/Python runtime 和 runner-owned cleanup；新增 `required_coverage`，未观察到的能力记录为 `unverified`，证据 `ok=false` 并以非零退出，不能以“部分检查通过”放行。已观察到的 `not_quoted` 和同 key 重试会明确记为 passed。

## 真实证据

使用命令：

```bash
T12_LANDED_COST_EVIDENCE=/private/tmp/map-t12-postfix-real-20260912-final \
  node backend/tests/t12_landed_cost_real_playwright.mjs
```

runner 会启动 `t12_landed_cost_local_harness.py` 与 Shopfront Vite，端口均动态分配；不使用 `route.fulfill`、mock provider、真实支付或部署。此次真实 fixture 的可验证事实：

- Shopfront 1440px / 390px 真实页面与真实 quote API 请求可运行；
- quote 返回 `quote_id`、USD、item/shipping charge 快照以及 `brokerage.status=not_quoted`、`amount_cents=null`；
- 缺失/null/空/非法/过期 quote、目的地/SKU/数量/币种不一致和 `not_quoted` 费用均在真实 Order API 侧 fail-closed；拒绝响应无 `order_id`；
- 相同 Idempotency-Key 的不完整费用重试保持相同拒绝结果，无订单、库存或支付副作用可观测证据；
- `required_coverage` 会把成功下单、confirmed brokerage `0/非 0`、税规并发变更、bundle 变化记录为 `unverified`，所以本命令在当前 fixture 上应以非零结束；这是真实未通过/未验证，不是 runner 故障伪报。

Shopfront 契约命令：

```bash
cd MAPstore/webfront/apps/shopfront
npm run verify:t12-landed-cost
npm run typecheck
```

## 剩余边界

1. 本轮已在隔离真实服务验证 confirmed brokerage `0/非 0`、not_quoted、成功下单、税规变更和 bundle 变更；对应结果以最终 evidence 为准。
2. `t12_acceptance` 只在非生产环境和隔离密钥下启用，不访问远程支付 provider，不代表真实扣款、退款、webhook 或生产支付通道。
3. 本地/隔离证据不代表生产部署、正式税务/物流 provider、生产 RLS、备份恢复、监控或商业配置批准。

## 共享 migration 0207 的列所有权与 downgrade 处理

共享工作树的 `backend/alembic/versions/20260912_0207_shop_quote_snapshot.py` 是 `0206` 之后的唯一 head。它对新增列和替换过的 bundle 唯一约束写入 ownership marker；升级时若同名列已经存在，不会再次添加，也不会写入“由 0207 创建”的 marker。downgrade 只会删除带有本次 marker 的对象，并在 marker 表缺失时直接 fail-closed，因此当前实现不会把未标记的预存同名列当成 0207 自己创建的列删除。

剩余风险是：历史数据库若复制/恢复了不完整的 marker，或 marker 与真实 schema provenance 不一致，单凭列名仍不足以证明 `quote_id`、`quote_snapshot`、`brokerage_fee_cents`、`bundle_version`、`product_bundle_items.variant_id` 和 `shipping_zones.brokerage_fee_cents` 的所有权。最终处理是生产 downgrade 前执行 migration history、marker、列定义/约束和备份 provenance preflight；任一对象所有权不明确就拒绝 downgrade，并先使用已验证备份/回滚方案处理，不允许直接 drop 同名列。

## T12 最后真实验收收口（2026-09-12）

本轮已将原先的 `unverified` 缺口改为可复现的隔离真实服务验收：

- 两个真实商家分别读取了 `ShippingZone.brokerage_fee_cents=0` 和 `275`，quote 返回 `confirmed`，金额分别为 `0` 和非零；另有 GB zone 保留 `NULL`，验证 `not_quoted` 的下单 fail-closed。
- 浏览器通过真实 `/v1/shop/quote` 获取完整 `quote_snapshot`，通过真实 `/v1/shop/orders` 创建成功订单；收款路径是显式 `t12_acceptance`，只在非生产环境和加密 harness 密钥下启用，生成测试 Checkout 引用但不访问远程 provider、不扣款，证据固定记录 `provider=t12_acceptance`、`environment=test`、`charged=false`。
- 旧 quote 生成后，隔离控制端使用同一真实 SQLAlchemy 数据库更新 US `TaxRule`，再提交旧快照，真实 Order API 在 Saga、库存和支付之前返回 `409 quote_stale`。
- 旧 bundle quote 生成后，隔离控制端调用 Catalog 的 `set_bundle_items()` 业务写路径变更子件/数量，真实 Order API 因 `bundle_version` 与 `composition_version` 变化返回 `409 quote_stale`，没有订单、库存或支付副作用。
- Playwright 使用 `/Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs` 和 `channel: "chrome"`；runner 未使用 `route.fulfill`、浏览器响应篡改或 mock provider。

这份证据证明的是本地隔离 authority、真实 API/数据库边界和非生产测试收银台路径，不是外部生产税务、物流、支付或部署证明；生产依赖清单与状态总表保持原结论不变。
