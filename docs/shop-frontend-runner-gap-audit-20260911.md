# Shopfront / ERP 统一 Unit Runner 差集审计

审计日期：2026-09-11

## 结论

当前统一 runner 的配置检查数为 `55`：其中 `51` 个属于 `unit`，`2` 个 `typecheck`，`2` 个 `build`。`unit` 包含 `50` 个 `nodeTest(...)` check，以及 1 个通过 npm 调用 ERP `verify:storefront-editor` 的 check。

因此当前统计为：

| 范围 | 当前 checks |
|---|---:|
| unit | 51 |
| typecheck | 2 |
| build | 2 |
| total | 55 |

这里的 `55` 是 runner 中声明的 checks 数，不是某次运行实际完成数。runner 按顺序执行并在首个失败处停止，若前置 check 失败，单次运行的实际执行数会小于 55。本审计没有运行测试，因此不对本次运行通过数作推断。

审计后建议把以下 5 个纯本地契约纳入统一 unit runner：

1. T02 商品目录控件可访问性契约
2. T03 购物车抽屉视觉分层契约
3. T09 精确规格组合与图片优先级契约
4. T09 精确 Offer 选择契约
5. T08/T10 店铺 API、版本并发和恢复边界契约

T05、T15、T16 在本轮没有符合“未接入、非重复、非外部依赖”的新增漏项：T05 的模块/编辑器契约已经接入，T15 的 merchant funnel 与退款摘要契约已经接入，T16 的订单详情契约已经接入。

## 建议纳入的差集

### 1. T02 目录筛选控件可访问性

- 路径：[catalog-controls.accessibility.contract.mjs](/Users/feifei/MAP/MAPstore/webfront/apps/shopfront/src/components/catalog-controls.accessibility.contract.mjs)
- 执行方式：在 Shopfront 工作目录执行 `node src/components/catalog-controls.accessibility.contract.mjs`
- 建议 runner id：`catalog-controls-accessibility-contract`
- 纳入理由：静态读取 `catalog-controls.tsx`，检查每个筛选控件的唯一 `id`、可见 label 关联、清除筛选和本地化的 rating/price reset 文案。
- 为何非重复：现有 `ui-accessibility-behavior` 是组件行为/触控契约；现有平台类目映射契约验证的是映射 CRUD。两者都没有覆盖本文件要求的筛选字段 label 关系和 reset 语义。
- 依赖边界：只读本地源码和 Node 内置 `assert/fs/path`，不启动服务、不访问数据库、不需要浏览器。

### 2. T03 购物车抽屉视觉分层

- 路径：[cart-drawer-visual.contract.mjs](/Users/feifei/MAP/MAPstore/webfront/apps/shopfront/src/lib/cart-drawer-visual.contract.mjs)
- 执行方式：在 Shopfront 工作目录执行 `node src/lib/cart-drawer-visual.contract.mjs`
- 建议 runner id：`cart-drawer-visual-contract`
- 纳入理由：检查抽屉 shell、scrim、panel 的隔离层级、透明度/不透明表面、RTL 放置、分组 CTA 与唯一主 CTA，以及 44px 关闭目标。
- 为何非重复：现有 `cart-drawer-behavior` 覆盖 Provider、关闭路径和焦点行为；现有 `support-floating-layout` 覆盖客服入口与浮动布局。本契约专门锁定抽屉视觉 stacking 和 CTA 层级，不能由上述行为测试替代。
- 依赖边界：只读本地 `layout.tsx`、`marketplace.css`，无 Playwright、无 harness、无外部服务。

### 3. T09 精确规格组合与图片优先级

- 路径：[variant-selection.contract.mjs](/Users/feifei/MAP/MAPstore/webfront/apps/shopfront/src/lib/variant-selection.contract.mjs)
- 执行方式：在 Shopfront 工作目录执行 `node --experimental-strip-types src/lib/variant-selection.contract.mjs`
- 建议 runner id：`variant-selection-contract`
- 纳入理由：检查规格组合必须精确匹配、重复组合 fail-closed，以及选中 SKU 的图片优先级和商品封面回退。
- 为何非重复：统一 runner 当前没有 `variant-selection.contract.mjs`；`offer-selection` 也未接入，且其职责是库存/可用 Offer 选择，不验证规格组合唯一性或图片 gallery 顺序。PDP 视觉契约验证的是页面层级和缺图状态，也不替代规格纯函数契约。
- 依赖边界：只依赖本地 TypeScript 模块和 Node assert，无 API、数据库、浏览器或 provider。

### 4. T09 精确 Offer 选择

- 路径：[offer-selection.contract.mjs](/Users/feifei/MAP/MAPstore/webfront/apps/shopfront/src/lib/offer-selection.contract.mjs)
- 执行方式：在 Shopfront 工作目录执行 `node --experimental-strip-types src/lib/offer-selection.contract.mjs`
- 建议 runner id：`offer-selection-contract`
- 纳入理由：锁定空选择时的可售 Offer 选择、显式选择缺货 SKU 的保留行为，以及移除 SKU/空列表的不可用状态，防止静默替换商品。
- 为何非重复：`variant-selection.contract.mjs` 关注规格组合和图片；`pdp-visual-hierarchy` 关注真实页面布局；当前三者都没有覆盖 Offer 状态机，因此属于独立 unit 契约。
- 依赖边界：只依赖本地 TypeScript 模块和 Node assert，不连接商品服务或支付 provider。

### 5. T08/T10 店铺 API、版本并发与恢复边界

- 路径：[storefront-api.contract.mjs](/Users/feifei/MAP/MAPstore/webfront/apps/erp/src/lib/storefront-api.contract.mjs)
- 执行方式：在 ERP 工作目录执行 `node src/lib/storefront-api.contract.mjs`
- 建议 runner id：`storefront-api-contract`
- 纳入理由：检查 storefront API 的 published revision 乐观并发字段、restore conflict、preview frame URL、ERP 角色边界、可见性类型和相关源码可转译性。
- 为何非重复：runner 当前的 `editor-fields` 实际执行 `verify:storefront-editor`，只覆盖编辑器 schema/字段；`storefront-preview-contract` 覆盖 preview frame 生命周期；`editor-history`/`editor-draft-reliability` 覆盖历史与草稿状态。它们没有覆盖本契约的 API revision guard、restore 409、角色边界和 API/editor/state 的联合转译检查。
- 依赖边界：只读 ERP 与共享包源码，使用 TypeScript 转译和 Node assert；不发 HTTP、不启动 ERP、不需要登录或外部服务。

## 已排除的差集

### 已经在 runner 中覆盖的相关契约

- T02：[t02-erp-auth-bootstrap.contract.mjs](/Users/feifei/MAP/MAPstore/webfront/apps/erp/src/lib/t02-erp-auth-bootstrap.contract.mjs) 与 [t02-erp-page-accessibility.contract.mjs](/Users/feifei/MAP/MAPstore/webfront/apps/erp/src/lib/t02-erp-page-accessibility.contract.mjs) 已直接登记。
- T05：[storefront-module-matrix.test.cjs](/Users/feifei/MAP/MAPstore/webfront/apps/erp/src/storefront/storefront-module-matrix.test.cjs)、未知模块行为、模块 presentation、presets、sort 等已登记。
- T08：[editor-history.test.cjs](/Users/feifei/MAP/MAPstore/webfront/apps/erp/src/storefront/editor-history.test.cjs)、[editor-draft-reliability.test.cjs](/Users/feifei/MAP/MAPstore/webfront/apps/erp/src/storefront/editor-draft-reliability.test.cjs) 已登记；`verify:storefront-editor` 通过 `editor-fields` check 登记。
- T10：[storefront-preview.contract.mjs](/Users/feifei/MAP/MAPstore/webfront/apps/erp/src/lib/storefront-preview.contract.mjs) 已登记，历史/草稿相关契约也已登记。
- T15：[merchant-funnel.contract.mjs](/Users/feifei/MAP/MAPstore/webfront/apps/erp/src/pages/merchant-funnel.contract.mjs)、退款摘要行为和相关经营 UI check 已登记。
- T16：[order-detail.contract.mjs](/Users/feifei/MAP/MAPstore/webfront/apps/shopfront/src/lib/order-detail.contract.mjs) 已登记。

### 历史 phase 一次性验证，排除

- [discovery.contract.mjs](/Users/feifei/MAP/MAPstore/webfront/apps/shopfront/src/lib/discovery.contract.mjs)、[compare.contract.mjs](/Users/feifei/MAP/MAPstore/webfront/apps/shopfront/src/lib/compare.contract.mjs)、[shopping.contract.mjs](/Users/feifei/MAP/MAPstore/webfront/apps/shopfront/src/lib/shopping.contract.mjs) 在现有 phase4 文档中作为一次性验证命令记录；本轮不重新纳入统一 runner，避免把历史 phase 回归与当前任务契约混成一组。
- `verify:phase4g`、root 的 `verify:phase4a`/`verify:phase4g`、ERP `verify:consolidation` 属于 phase/整合验证，不作为 unit check。

### 外部服务、真实浏览器或 harness，排除

- `acceptance/*.playwright.mjs`、`acceptance/*.runner.mjs`、`acceptance/*harness*`、真实订单/报价/归因 runner 均不纳入 unit runner。
- 它们需要真实隔离 API、数据库、Chrome 或动态端口，属于真实服务验收；统一 runner 的报告也明确排除 real-service browser journeys、backend regressions、production rollout 和 live payment/refund。

### 本轮指定任务之外，保留为独立 verify 脚本

以下脚本是可直接执行的本地契约，但不属于本次重点 T02/T03/T05/T08/T09/T10/T15/T16 的新增漏接项；本轮不把它们伪装成差集修复：

- Shopfront 的 `verify:registration`、`verify:payment-availability`、`verify:product-seller`、`verify:cart-groups`、`verify:cart-review`、[cart-labels.contract.mjs](/Users/feifei/MAP/MAPstore/webfront/apps/shopfront/src/lib/cart-labels.contract.mjs)：分别属于账号、支付可用性、交易身份、分组结账、购物车复核和标签翻译边界，建议在对应 T13/账号专项中单独决定是否纳入。
- ERP 的 `verify:data-transfer`、`verify:trade-documents`、`verify:product-trade-fields`、`verify:sku-matrix`、`verify:purchase-currency`、`verify:registration`、`verify:ecommerce-boundary`、`verify:platform-commerce`：属于导入、贸易单据、商品贸易字段、采购或 ERP 整合边界，不是本轮指定前端 runner gap。

## 建议的最小接入顺序

1. 先接入 `catalog-controls-accessibility-contract`、`cart-drawer-visual-contract`，它们分别补齐 T02/T03 当前静态契约缺口。
2. 接入 `variant-selection-contract`、`offer-selection-contract`，形成 T09 精确 SKU/Offer 的纯 unit 防线。
3. 接入 `storefront-api-contract`，补齐 T08/T10 的 API 并发与恢复边界。

本审计仅新增本文件作为交付物；没有修改源码、测试、package.json、README 或统一 runner，也没有运行测试、浏览器验收、外部服务或 Git。
