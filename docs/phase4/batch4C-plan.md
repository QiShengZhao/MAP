# Phase 4 · Batch 4C — 商城决策与交易纵切

日期：2026-09-02 · 状态：**PARTIAL：比较 → PDP → hosted checkout 恢复及会员订单详情/售后纵切已实现；provider/真实 E2E 待验**

## 审计结论

| 领域 | 真实现状 | 4C 决策 |
|---|---|---|
| 商品详情 | `GET /v1/shop/products/{id-or-slug}`；返回名称、描述、价格、划线价、币种、税展示字段、库存、规格、评价摘要等 | PDP 继续只展示响应事实；商家描述显式标注，库存/税/政策边界清楚 |
| 比较 | 未发现比较专用 API；商品详情 API 可按商品逐个读取 | 新增版本化 localStorage 比较工作区，保存商品引用（id/slug/shop），比较页重新请求真实详情，不把快照当最终价格/库存 |
| 配送 / 税费 | `GET /v1/shop/quote` 要求国家与购物车商品；目的地不在 PDP/比较页时无法得出配送承诺 | 比较中的配送显示 Unknown，并说明结账时按目的地 quote；不做本地运费计算 |
| 购物车 | localStorage `mapshop_cart`；加购保留 API 返回商品价格，限制单店铺；结账前通过 quote 获取运费/税费/总额 | 保留现有跨卖家保护、幂等下单与 quote gate；比较入口不改变 authority |
| 结账 / 支付 | `POST /v1/shop/orders` + `Idempotency-Key` 返回 `pending_payment` 订单与可选 `checkout_url`；会员订单列表 / guest token lookup 可复核订单状态，但没有独立 payment-confirm 或稳定 resume URL 契约 | create-only 不视为成功；本地仅保存版本化商品引用/数量/shop、幂等键和订单号，按真实订单状态确认后才清购物车；已有订单号的 pending 禁止再次带任意地址 create，必须继续支付/刷新状态或开始新结账；无 resume URL 时保留购物车并提示重试 |
| 订单 / 售后 | 会员 `GET /v1/shop/orders`、`GET /v1/shop/orders/{id}`；详情返回真实商品、金额、状态及 `shipments[].events[]/tracking_no`；会员动作 API 覆盖 pay、cancel、refund、cancel-refund、confirm-receipt、return，游客仅 `POST /v1/shop/guest/orders/lookup` 只读查单 | `/orders/:orderId` 仅登录会员可进入；每个真实动作完成后 refetch 订单与退货列表。review/rebuy 没有 order-scoped authority，保持 unavailable，不伪造按钮 |

## 本轮实现

- `src/state/compare.ts`：`mapshop_compare_v1` 持久化 schema，`version=1`、最多 3 个商品、校验坏数据并 fail closed；跨标签页同步。
- `src/pages/shop.tsx`：列表/分类/PDP 加入比较；新增比较页，展示价格、税展示、库存、规格、商家描述与配送 Unknown；逐商品重新请求真实 PDP；移除/清空/进入详情可用。
- `src/App.tsx`：增加 `/compare` 路由。
- `src/lib/compare.contract.mjs`：先测后实现的 schema/version、上限、坏版本 fail-closed 与序列化回环契约。
- PDP 信任条新增“Store policy (not a product-specific promise)”与商家描述标识，避免把通用政策写成商品事实。
- `src/state/pendingCheckout.ts`：`mapshop_pending_checkout_v1` 只保存 schema/version、非 PII 篮子引用、幂等键和订单号；未知/污染数据 fail closed，稳定 cart-intent fingerprint 只在同篮子时恢复幂等键。
- `src/pages/shop.tsx`：hosted checkout 跳转前不清购物车；回站后通过会员订单列表或 guest lookup 重新获取状态，仅 `paid`/发货/退款状态可显示成功；本地持久化 URL 永不导航，只有重新验证 API 响应 URL 才可继续支付。
- `src/pages/shop.tsx`：同篮子 pending 已有 `order_no` 时 fail-closed 阻止重复 `createOrder`，仅提供真实 lookup 状态刷新、API 返回的 resume URL 与“开始新的结账”（清旧 pending/key、保留购物车、清空本地表单）；只有 pending 仅有幂等键而无订单号时才允许同 key 重试，后端 409 显示内容变化恢复路径。
- `src/lib/pending-checkout.contract.mjs`：覆盖 envelope 去 PII/价格/URL、坏版本 fail-closed、同篮子刷新复用、数量变化失效与 UI 不信任本地 URL。

### 会员订单详情与真实售后动作

- `src/pages/shop.tsx` 注册 `/orders/:orderId`，只在会员登录态调用 `GET /v1/shop/orders/{id}`；真实详情展示订单行/金额/状态、`shipments`、承运商、`tracking_no` 及每票 `events`。
- 详情页只调用已有服务端 API：`POST /v1/shop/orders/{id}/pay`、`cancel`、`refund-request`、`refund-request/cancel`、`confirm-receipt`、`returns`，并用 `GET /v1/shop/returns` 按订单过滤退货记录；动作成功后同时 invalidate/refetch 订单详情与退货列表，失败显示错误且不乐观改状态。
- pay 只接受本次 `pay` API 响应的 `checkout_url` 并立即离站；绝不从 localStorage pending envelope 或旧 URL 导航。`paid` 响应才视为无需跳转。
- 游客页面只调用带 `order_no + token` 的 `POST /v1/shop/guest/orders/lookup`，展示只读订单卡，不暴露会员详情或任何写动作；guest 取消等后端能力不在本纵切 UI 中启用。
- review/rebuy 没有 order-scoped authority，明确展示 unavailable；全站评价/待评价 API 不被冒充为订单详情动作，rebuy 也不从历史快照生成下单。

## 明确边界 / PARTIAL

- 比较工作区只保存引用，不缓存价格、库存或税费作为权威；重新加载失败的商品显示不可用，字段显示 Unknown。
- 配送、最终含税价格和支付方式仍只能依赖结账时真实 quote/payment-methods；比较页不推测这些值。
- 会员订单详情当前已有真实物流 `shipments/events/tracking_no` 与退货申请 API；仍没有 review/rebuy 的 order-scoped authority、换货/补购 API。订单页对缺失能力只显示 unavailable/政策链接，不能生成假动作。
- 当前 create-order 与 pay-order 响应的 `checkout_url` 只能用于本次真实 API 响应的离站跳转；guest/member 订单详情未稳定返回 resume URL 时，回站只能展示真实状态与重试，不能推测付款成功或使用被篡改的 localStorage URL。
- 会员动作成功后只通过真实详情/退货 API refetch 确认状态；guest 查单保持只读，不能借用会员 token 或前端 guard 扩大权限。
- cart fingerprint 仅用于商品篮子身份，不保存 PII/hash，也不声称地址、邮箱等 payload 等价；因此已有订单号时不会以同一幂等键提交新地址，避免 409 或错误复用旧订单。
- 尚未在真实支付 provider 完成回跳/支付 webhook 的浏览器 E2E；本地自动证据覆盖持久 envelope、篮子匹配、状态门禁与不清购物车，provider 回跳仍为 PARTIAL。
- 新增 4C 文案写入英文权威字典，其他 21 语言继续使用现有英文回退；逐语翻译归 4G 未完成项。

## 验收门禁

1. `node --experimental-strip-types src/lib/order-detail.contract.mjs`：会员 `/orders/:orderId`、真实动作 API、shipments/events/tracking、guest 只读与 review/rebuy unavailable 契约。
2. `node --experimental-strip-types src/lib/compare.contract.mjs`：schema/version、去重、上限、坏版本 fail-closed、序列化回环。
3. `node --experimental-strip-types src/lib/discovery.contract.mjs`：4B 搜索错误态与发现契约回归。
4. `node --experimental-strip-types src/lib/pending-checkout.contract.mjs`：pending envelope 约束、同篮子恢复与篮子变化失效；已有订单号阻止二次下单、409 与恶意 URL 恢复路径。
5. `npm run typecheck` 与 `npm run build` 通过。
6. 浏览器验收：从列表/PDP 加入比较、刷新后保留、移除/清空、超过 3 个被拒绝；API 真值对比；配送 Unknown；结账 quote/下单失败可重试且购物车不丢；会员 `/orders/:orderId` 详情和动作后 refetch；guest 只读；pay 只使用本次 API `checkout_url`；RTL/键盘可用。

门禁结论：比较→PDP→交易错误恢复与 fail-closed hosted checkout 恢复可验收；订单售后及真实 provider 回跳 E2E 维持 PARTIAL，直到相应 API/provider 环境可验证。

本轮验证记录（2026-09-02，含幂等/地址边界及订单详情纵切）：`node --experimental-strip-types src/lib/order-detail.contract.mjs` 通过；`node --experimental-strip-types src/lib/pending-checkout.contract.mjs` 通过；`node --experimental-strip-types src/lib/compare.contract.mjs` 通过；`node --experimental-strip-types src/lib/discovery.contract.mjs` 通过；`node src/lib/analytics-v1.contract.mjs` 通过；shopfront `npm run typecheck` 通过；shopfront `npm run build` 通过；webfront `npm run verify:phase4g` 通过（真实 provider 回跳、真实 guest/member E2E、设备/部署级浏览器检查仍按上文 PARTIAL）。
