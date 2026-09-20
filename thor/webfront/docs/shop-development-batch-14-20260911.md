# Shop development batch 14: T16 内容导购到真实订单归因（2026-09-11）

## 目标

将真实 journal 内容点击连接到精确商品/SKU、购物车、checkout 和已确认订单，并保证 consent 服务故障不会阻塞买家购物。ERP 保持桌面网页边界，不涉及扣款、生产部署或手机版 ERP。

## 开发清单

1. 内容入口只读取真实已发布 journal 和真实商品/SKU 关联；来源能力由服务端签发并绑定内容租户、商家租户、商品与精确变体。
2. Shopfront 只传不透明来源 token，PDP、购物车和 checkout 保留同一精确 SKU 上下文，不能按标题、slug 或客户端金额推断来源。
3. Order 服务端验证当前 consent receipt、会话、卖家、商品和变体事件，合法才保存来源快照；撤回后停止后续可选分析，不补采历史。
4. 支付成功只来自服务端确认的 paid Order/provider reference；失败支付不产生成功事实，重复回执幂等，退款独立于 GMV 和净额。
5. consent GET/POST 失败时 analytics off/fail-closed；“继续且不采集”只关闭遮罩，不创建服务器 consent；服务恢复后仍可重新明确同意或撤回。
6. Shopfront 验收 1440/390；ERP 仅验收桌面 1440；两商家使用隔离数据并验证同 slug 不串租户。

## 专属 Codex 提示词

### 后端归因与 Order 事实

```text
在 /Users/feifei/MAP 继续 T16。核对 journal 商品关联、Catalog、Order 和现有 T15 交易事实，补真实内容来源到订单的最小缺口。服务端签发并验证绑定内容租户、商家租户、product_id、variant_id 的不透明能力；客户端原始 token、金额、支付状态不得落库。只从 paid Order/provider verified fact 生成 payment_success，稳定幂等，失败支付不计成功，退款与 GMV/净额分口径，跨商家 fail-closed。补专属测试和可回滚迁移，不改支付 provider，不 mock，不扣款，不部署。
```

### Shopfront consent 与来源传递

```text
在 /Users/feifei/MAP 继续 T16 Shopfront。复用真实 journal、PDP、购物车、checkout 和 consent store，确保来源 token 精确绑定真实 SKU 并随链路传递。GET/POST consent 失败必须 analytics off/fail-closed；提供明确“继续且不采集”关闭遮罩但只写本地 dismiss，绝不伪装服务器 consent 或补采历史；服务恢复后重新明确同意和撤回仍可用。保持买家 1440/390，不动 ERP 移动范围，不使用 route.fulfill/mock。
```

### ERP 经营展示

```text
在 /Users/feifei/MAP 继续 T16 ERP。仅改桌面 ERP 经营展示，消费 Order 服务端确认的内容归因和 T15 交易事实，按商家/内容来源隔离显示 confirmed orders；不信任客户端成交金额或支付状态，不把平台总量替代商家归因，不增加手机版 ERP。补专属桌面验收，不 mock、不部署。
```

### 真实 Playwright 验收

```text
在 /Users/feifei/MAP 启动 t16-content-order-attribution.runner.mjs，自包含启动隔离 Catalog/Order/ERP API、Shopfront 和 ERP，等待 health 后用绝对 Playwright runtime 与 chromium.launch({channel:'chrome'})。真实验证 1440/390 consent 服务故障→继续购物→恢复→明确同意→撤回；两商家同 slug、内容→PDP→精确 SKU→add_to_cart→begin_checkout→confirmed order；失败支付、重复确认、退款/GMV/净额、商家隔离和 ERP 桌面展示。禁止 route.fulfill/mock/扣款/部署，输出 evidence.json，发现 T16 专属实际 bug 才最小修复并复验。
```

## 交付与证据

- 后端专项：`backend/tests/test_t16_content_order_attribution.py`，`2 passed`。
- 真实 runner：`node MAPstore/webfront/apps/shopfront/acceptance/t16-content-order-attribution.runner.mjs`，隔离 API、Shopfront、ERP 和系统 Chrome 自动启动并清理。
- 最终证据：`/tmp/map-t16-content-order-1789126668205/evidence.json`。
- 通过范围：consent 故障恢复与明确同意/撤回、同 slug 两商家隔离、精确 SKU 来源、真实加购/结账、失败支付、确认幂等、退款/GMV/净额及 ERP 桌面展示。
- 限制：这是隔离本地真实服务证据，不是生产部署；没有业务 mock、`route.fulfill`、扣款或 git 提交。
