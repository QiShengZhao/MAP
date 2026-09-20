# T03 Shopfront 购物车抽屉视觉层级

日期：2026-09-11

## 目标

修复真实 1440px/390px 截图中购物车抽屉内容与原页面、scrim 混层的问题。范围严格限定为 `CartDrawer` 的 surface/overlay 视觉表达、视觉契约与真实 Playwright 证据；不修改 `CartProvider`、焦点恢复逻辑、客服安全栏、搜索、PDP、consent、ERP 或后端。

## 实现

- 抽屉根节点建立独立 stacking context，scrim 固定为全屏后层，面板固定为 `z-index: 1` 的不透明白色表面。
- 桌面面板限制为最多 512px，390px 视口占满宽度；边框、反向阴影和 header/footer 阴影建立明确边界。
- 商品分组改为独立卡面，金额与商品操作在组内分层；分组结账使用次级 outline 样式，底部“复核购物车”保留唯一 primary CTA。
- 关闭按钮和现有数量操作继续保持 44px 触控目标；逻辑方向规则让 RTL 抽屉从 inline-end 出现。
- 未改变关闭、Escape、遮罩、Tab focus trap 和触发器卸载后的安全焦点回退。

## 契约与验收

组件视觉契约：

```bash
node MAPstore/webfront/apps/shopfront/src/lib/cart-drawer-visual.contract.mjs
```

真实服务与浏览器验收：

```bash
node MAPstore/webfront/apps/shopfront/acceptance/t03-cart-drawer-visual.runner.mjs
```

runner 使用真实隔离 Catalog/Order/Platform ASGI 服务、真实 SQLite fixture、Shopfront Vite 与 Playwright Chrome；不使用 `mock` 或 `route.fulfill`，不部署、不扣款。它在 1440px/390px 检查真实商品和分组金额、唯一主 CTA、面板不透明度、scrim 全屏覆盖、面板层级/边界、44px 控件、横向溢出、关闭焦点恢复及 runtime/console errors，并保存两张抽屉截图和 `evidence.json`。

证据目录：`/tmp/map-t03-cart-drawer-visual-<timestamp>/`。机器结果以该目录的 `evidence.json` 为准；失败不会被包装成通过。

## 本轮结果

- 视觉契约：`cart drawer visual contract: ok`。
- 既有 CartDrawer 行为契约：`1/1` 通过，关闭按钮、遮罩、Escape 和触发器卸载后的安全焦点回退保持通过。
- 真实 Chrome Playwright：`28/28` 通过，覆盖 1440px/390px；两种视口均为不透明 `rgb(255, 255, 255)` 面板、面板 `z-index: 1`、scrim `z-index: 0`，真实 API 200 响应 28 条，runtime errors `0`、console errors `0`。
- 截图：[`cart-drawer-1440.png`](/tmp/map-t03-cart-drawer-visual-final-20260911/cart-drawer-1440.png)、[`cart-drawer-390.png`](/tmp/map-t03-cart-drawer-visual-final-20260911/cart-drawer-390.png)。
- 本地隔离验收，不代表生产部署、真实支付或生产 provider 已验证。
