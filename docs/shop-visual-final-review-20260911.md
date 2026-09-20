# MAP Shop 最终视觉只读复核

日期：2026-09-11  
复核方式：只查看用户指定的最新截图与对应 `evidence.json`；未启动服务，未修改代码、测试、README 或状态，未执行 Git。

## 总结

- P0：0。没有截图直接证明的阻断级视觉问题。
- 原 6 个 P1：5 个已关闭，1 个证据不足。
- 1440px：核心商品、搜索、抽屉和结账状态已不像纯 demo，但缺图商品和低密度结果仍有“隔离验收环境”的观感。
- 390px：主流程可以辨认，抽屉与结账费用状态清楚；分析偏好已移入页面顶部文档流安全栏，不再覆盖店铺商品标题。

## 原 6 个 P1 逐项判定

| # | 问题 | 判定 | 截图直接依据 |
|---:|---|---|---|
| 1 | 移动端浮层遮挡正文 | **已关闭** | 本轮真实证据 [merchant-store-preferences-390.png](/tmp/map-t03-consent-ui-1789141695784/merchant-store-preferences-390.png) 显示入口位于顶部安全栏；bounding box 为 `x=16,y=186,w=358,h=44`，`main` 从 `y=239` 开始，首个商品卡从 `y=688.3` 开始，无重叠。1440px 证据 [merchant-store-preferences-1440.png](/tmp/map-t03-consent-ui-1789141695784/merchant-store-preferences-1440.png) 的入口为 `x=12,y=1044,w=74,h=44`，首个商品卡为 `x=112,y=611,w=292,h=385.7`，无重叠。 |
| 2 | 购物车抽屉层级与对比度不足 | **已关闭** | [cart-drawer-1440.png](/tmp/map-t03-cart-drawer-visual-final-20260911/cart-drawer-1440.png) 与 [cart-drawer-390.png](/tmp/map-t03-cart-drawer-visual-final-20260911/cart-drawer-390.png) 显示不透明白色抽屉、清晰边界、后置 scrim、独立金额与 CTA；未见内容混层。 |
| 3 | 搜索筛选有无标签重复控件 | **已关闭** | [search-zero-with-suggestions-1440.png](/tmp/map-t03-i18n-filters-final-20260911/search-zero-with-suggestions-1440.png) 与 [search-zero-with-suggestions-390.png](/tmp/map-t03-i18n-filters-final-20260911/search-zero-with-suggestions-390.png) 中控件分别显示 `Brand`、`Catalog currency`、`Minimum rating`、`Price range`、`Clear filters`、`Sort by`；未见重复 `View all`。 |
| 4 | 英文页面混入中文缺图文案 | **已关闭** | [pdp-missing-long-1440.png](/tmp/map-t03-i18n-filters-pdp-final-20260911/pdp-missing-long-1440.png)、[pdp-missing-long-390.png](/tmp/map-t03-i18n-filters-pdp-final-20260911/pdp-missing-long-390.png) 与 [search-zero-with-suggestions-1440.png](/tmp/map-t03-i18n-filters-final-20260911/search-zero-with-suggestions-1440.png) 的英文页面统一显示 `Product image unavailable`；未见中文缺图 fallback 混入。 |
| 5 | PDP 缺图占据过大的主视觉面积 | **已关闭（P1）；保留 P2 打磨项** | [pdp-missing-long-390.png](/tmp/map-t03-pdp-visual-hierarchy-final-20260911/pdp-missing-long-390.png) 中缺图媒体已压缩，标题、卖家、价格、目的地摘要进入首屏；1440px [pdp-missing-long-1440.png](/tmp/map-t03-pdp-visual-hierarchy-final-20260911/pdp-missing-long-1440.png) 的媒体仍较醒目，但高度处于商品主图的正常主视觉区间。缺图本身是诚实状态，不应补生成商品图。 |
| 6 | 商家目录直接暴露验收 fixture 语气 | **证据不足** | 本次指定的最新目录证据中没有商家目录截图。不能用未列入本次清单的旧截图判定仍存在或已关闭；也不能把 T12 的 [merchant-a-product-1440.png](/private/tmp/map-t12-strict-final-20260911-v6/merchant-a-product-1440.png) 和 [merchant-b-checkout-390.png](/private/tmp/map-t12-strict-final-20260911-v6/merchant-b-checkout-390.png) 当作目录证据。 |

## 1440px / 390px 视觉检查

### 遮挡与混层

- 购物车抽屉在两个尺寸都已形成独立的不透明表面，scrim 位于后层，未再看到 PDP 与购物车内容叠在一起。
- checkout 的客服入口在 [checkout-1440.png](/tmp/map-t03-support-floating-layout-final-20260911/checkout-1440.png) 和 [checkout-390.png](/tmp/map-t03-support-floating-layout-final-20260911/checkout-390.png) 中没有压住输入项。
- 店铺 390px 的分析偏好入口已在文档流安全栏中，入口底部 `y=230` 小于主内容起点 `y=239`，商品卡起点 `y=688.3`，不覆盖商品标题。

### 控件标签与语言

- 搜索筛选在 1440px 和 390px 都有可见字段归属，零结果、相关推荐和搜索结果视觉分区明确。
- 英文 PDP、搜索结果和缺图卡片使用英文 fallback。中文店铺截图使用中文是语言状态切换，不判定为混杂。

### 缺图与低密度

- 390px 缺图 PDP 已从“占满首屏的空画布”变为紧凑媒体区，真实标题、卖家、价格和费用摘要可见，因此原 P1 关闭。
- 1440px 缺图媒体仍是大块浅色占位，视觉上仍比真实商品图弱，但当前更适合列为 P2：这是缺图状态的品牌化与信息密度问题，不是移动端首屏阻断。
- 搜索相关推荐只有少量卡片，宽屏右侧有明显空白；截图能证明低密度，不能证明生产商品量不足。

### Fixture 可见边界

- 指定的最新证据没有商家目录截图，因此不对原 P1 #6 做真假判定。

## 本轮修复与真实复验

- 修复范围仅为 `AnalyticsConsentPreferences` 的入口布局 CSS、其聚焦契约和 consent Playwright runner；同意采集规则、SupportWidget、cart、搜索业务、PDP、ERP 与后端未修改。
- 移动端全 Shopfront 工具容器使用文档流安全栏，入口保持可发现、至少 `44x44`、原生键盘焦点可见；桌面入口保持 fixed 且不覆盖商品卡。
- 契约通过：`node MAPstore/webfront/apps/shopfront/src/components/analytics-consent-ui.contract.mjs`。
- Shopfront typecheck 通过：`npm --prefix MAPstore/webfront/apps/shopfront run typecheck`。
- 最终一次动态 API + Chrome Playwright 证据：`/tmp/map-t03-consent-ui-1789141695784/evidence.json`。店铺 1440/390、购物车 1440、checkout 390 的布局、44px、文档流、bounding-box、溢出、同意→撤回与跨标签同步检查共 `62/62` 通过，runtime errors `0`，unexpected console errors `0`。
- 同一 runner 新增的 search 390 用例在等待真实搜索页 consent 错误态时超时，未伪报通过；失败记录保留在上述 `evidence.json`，未生成该失败阶段截图，也未继续重试。预期的 consent GET 中断和真实缺图 `404` 浏览器信号单独记录为 `expectedConsoleErrors`。

## 最后 P1 修复后的统一结果

- 冻结后的完整前端回归 `scope all` 已通过：实际总组 `60/60`，其中 `56 unit + 2 typecheck + 2 build`，无未执行组。
- 新报告：[map-shop-luna-full-release-final-20260911-v3.json](/tmp/map-shop-luna-full-release-final-20260911-v3.json)。该报告只代表本地前端 unit/typecheck/build，不替代真实服务、生产部署或支付验收。
- 完整回归输出中的警告为测试环境 Vite WebSocket 绑定 `EPERM`、依赖重新优化提示；没有业务失败、没有失败组，也没有修改业务代码或测试。
- 结合本轮真实 consent 证据，唯一明确的移动端视觉 P1 已关闭；剩余 search 390 consent 错误态超时仍按失败证据保留，不改写为通过。
- T12 截图中的 `Collection Merchant a`、`collection-shop-b` 等名称明显带有隔离验收语气，但这些截图是测试环境证据，不能推断生产数据污染。

### Checkout 费用状态

- [merchant-a-product-1440.png](/private/tmp/map-t12-strict-final-20260911-v6/merchant-a-product-1440.png) 直接显示运费、税费/关税金额，以及“Brokerage is not quoted”的非零假设说明，未把未知费用显示成 0。
- [merchant-b-checkout-390.png](/private/tmp/map-t12-strict-final-20260911-v6/merchant-b-checkout-390.png) 明确列出运费、税费、关税，并用黄色/红色状态卡说明费用尚未完整报价，主按钮处于不可提交状态。
- [merchant-a-checkout-1440-failed.png](/private/tmp/map-t12-strict-final-20260911-v6/merchant-a-checkout-1440-failed.png) 在目的地不支持时显示 shipping unavailable 和 payment unavailable，而不是继续展示可下单的假成功状态。
- 因此 checkout 费用状态的“可见语义”已关闭；截图不证明真实支付、生产税务或物流 provider 已接通。

## 当前仍像 demo 的地方

1. **P1：390px 店铺页浮层遮挡。** 用户能看到商品卡标题被“分析偏好”入口截断，这是最直接的验收环境感。
2. **P1：商家目录无法确认。** 缺少本轮指定的最新目录截图，不能把旧 fixture 画面算作已解决，也不能据此宣称生产污染。
3. **P2：缺图和 sparse state。** 大块 patterned placeholder、少量相关推荐和空白货架仍会让页面显得像隔离数据集；这是视觉打磨项，不能等同于业务功能缺失。
4. **P2：T12 隔离命名。** 只在验收截图中可见的商家/商品命名带测试感，属于证据环境边界，不纳入生产质量判断。

## 建议排期

- P1：把 390px 店铺页的分析偏好入口移入安全文档流，或为商品卡和状态卡预留固定底部安全区；复验店铺 1440/390 两张最新截图。
- P1：补采商家目录 1440/390 最新截图，使用真实商家资料或明确设计化空态；不要把验收 fixture 文案作为用户可见内容。
- P2：继续压缩缺图桌面媒体的空白感，强化“暂无商品图片”的信息层级；完善低密度结果的结束提示、下一步入口或推荐布局。

## 证据限制

本复核只依据截图直接可见内容。`evidence.json` 中的 API、焦点、触控尺寸、幂等、同意同步、运行时错误和支付阻断断言不转写为视觉通过；截图也不能证明生产部署、真实支付、生产商家数据、税务 provider 或物流 SLA。
