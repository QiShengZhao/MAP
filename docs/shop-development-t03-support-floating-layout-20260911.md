# T03 Shopfront 客服浮动入口安全区（2026-09-11）

## 范围

本项仅处理 Shopfront 客服入口在移动购物车相关页面上的遮挡风险：浮动入口组件、Shopfront 相关 CSS、专属契约/Playwright 验收、README 与本报告。没有修改 `CartProvider`、购物车抽屉焦点恢复、搜索、PDP、分析 consent、ERP 或后端。

## 产品规则

- 首页、搜索、类目、PDP 等普通页面：客服入口保持右下角 fixed，继续易发现。
- `/cart`、`/checkout`：客服入口进入页面顶部的文档流安全栏，不再覆盖商品数量、地址输入、错误文案或结算按钮。
- 购物车抽屉打开：Layout 进入同一安全区状态；抽屉自身仍由既有 `CartDrawer` 管理，客服入口不提升到抽屉之上，也不参与抽屉焦点恢复。
- 1440px 与 390px：入口最小宽高 `44x44`；移动安全栏展示文字，普通页保持紧凑图标入口；页面不得横向溢出。
- 键盘：入口是原生 button，保留可见焦点与 `aria-label`。

## 实现

- `App.tsx` 依据当前路由与既有 `UIProvider.cartOpen` 生成 `shop-global-utilities-safe` class。
- `SupportWidget.tsx` 暴露 `data-support-placement=flow|floating`，只用于真实验收和可观察性，不改变客服 API 或会话行为。
- `marketplace.css` 对安全区子项覆盖 fixed 定位，提供桌面/移动间距与 44px 触控边界；普通页 fixed 样式保持不变。

## 验收

聚焦契约：

```text
node MAPstore/webfront/apps/shopfront/src/components/support-floating-layout.contract.mjs
```

真实验收：

```text
node MAPstore/webfront/apps/shopfront/acceptance/t03-support-floating-layout.runner.mjs
```

该 runner 启动仓库的真实隔离 API、Shopfront Vite 与系统 Chrome Playwright，不使用 `mock` 或 `route.fulfill`。证据目录由 `T03_SUPPORT_ARTIFACT_DIR` 指定，包含 `evidence.json`、1440/390 的首页、购物车页、checkout 与抽屉截图。验收检查 placement、computed position、入口尺寸、viewport 边界、与 cart/checkout 页面可见控件无几何重叠、抽屉关闭后的原触发器 focus、横向溢出，以及 runtime/console error。

最终执行结果：`40/40` 通过，runtime errors `0`，console errors `0`。证据文件为 `/tmp/map-t03-support-floating-layout-final-20260911/evidence.json`；截图为 `home-1440.png`、`cart-1440.png`、`checkout-1440.png`、`home-390.png`、`cart-390.png`、`checkout-390.png`。购物车抽屉迁移到 safe flow 和关闭后的原触发器 focus 均在证据检查中通过。

## 边界

本地隔离服务和浏览器验收不代表生产部署；本项不执行生产部署、真实付款或退款，不使用生产商家数据。
