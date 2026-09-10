# Phase 4F · Shopfront analytics consent boundary

日期：2026-09-02 · 状态：**BLOCKED by missing shopfront consent authority**

## 审计结论

shopfront 当前没有可验证的持久化 analytics consent 状态、同意版本或撤回入口。现有隐私政策页和 email preferences 是说明/营销邮件控制，不是 analytics consent authority；`mapshop.analytics.sid` 也不能被解释为同意。后端 v1 `CommerceSignal` contract 的 `not_required` 不是前端可自行授予的法律/产品分类。

因此本轮不把任何事件升级为 v1 `not_required`，不创建默认同意，也不把环境变量/feature flag 当用户同意。

## 当前事件边界

| 事件 | 当前行为 | 依据 |
|---|---|---|
| `product_view`、`add_to_cart`、`begin_checkout`、`payment_redirect`、`payment_fail`、`page_view`、`compare` | 保留既有 legacy `/v1/shop/track` best-effort 行为，明确不是 v1 合规上报；无 `consent`/v1 idempotency envelope | 避免无授权改变既有漏斗行为；这些调用不含搜索自由文本，但 legacy 行为仍需后续 authority 迁移 |
| `search`、`search_click`、`return_reason` | 在客户端入口直接 return，不请求后端 | 当前 consent unknown，query/reason 等自由文本不能落库 |
| 未来任意 v1 事件 | 仅 `sendShopfrontSignal` adapter，必须调用方传入真实 authority 解析出的 `consent: "granted"`；`unknown`、`denied`、`not_required` 均 fail closed | `not_required` 不由前端自行推断；服务端只接受 allowlist payload/context |

## v1 adapter 约束

- `src/lib/analytics.ts` 的 `sendShopfrontSignal` 是未来 authority 接入点，所有事件使用 `shopfront:<event>:<logical-id>` 稳定幂等键；相同 logical id 重试复用 key，不同 event 命名空间隔离。
- context 仅允许 `page`、`device`、`country`、`placement`、`experiment`；meta 仅允许后端 v1 allowlist。`query` 默认被过滤，只有 authority-backed `granted` adapter 才可显式允许。
- 当前 `trackFunnel` 和非搜索 `trackShopEvent` 继续走显式 legacy compatibility path，不能被看作 v1 consent 证明。

## 本轮改动与验证

- `src/lib/analytics.ts`：加入 v1 future adapter、consent gate、稳定幂等 key、meta/context allowlist；所有当前 v1 默认路径保持 unknown/no request。
- `src/api/track.ts`：漏斗埋点保持 legacy path，未伪造 `not_required`；搜索类事件仍由 analytics 入口阻断。
- `src/lib/analytics-v1.contract.mjs`：验证无 authority 下 unknown/denied/not_required 不 fetch、granted 才允许 future adapter、query 不进入默认 payload、context allowlist、key 稳定与跨事件隔离。

自动验证：

1. `node --experimental-strip-types src/lib/analytics-v1.contract.mjs`
2. `node --experimental-strip-types src/lib/pending-checkout.contract.mjs`
3. `node --experimental-strip-types src/lib/compare.contract.mjs`
4. `node --experimental-strip-types src/lib/discovery.contract.mjs`
5. shopfront `npm run typecheck`、`npm run build`
6. webfront `npm run verify:phase4g`

## Blocker / 下一步

本轮自动证明了客户端 v1 gate、敏感字段/自由文本过滤、context allowlist 和幂等 key 规则；未证明真实 opt-in，因为 authority 不存在。要开启 v1，需产品/法务提供真实 consent authority（持久化状态、版本、撤回语义和事件分类），再把明确 `granted` 注入 adapter，并为 legacy operational 事件制定迁移门禁。部署级 network/browser 观察仍需在 authority 接入后复验。
