# T03 PDP 缺图与长标题首屏层级收口（2026-09-11）

## 范围

本记录只覆盖 Shopfront 商品详情页（PDP）在 1440px 与 390px 下的主图、缺图状态、长标题和购买决策信息层级。ERP、搜索结果逻辑、consent、T02 runner、后端和真实商品图片生成均不在本次范围内。

## 产品规则

- 缺图只显示明确的“暂无商品图片”状态、真实商品名称的可访问标签和非商品化首字母标识，不生成、不拼接、不冒充真实商品图。
- 有图继续使用真实 `src`，稳定容器保留 `object-contain`，不裁切商品主体。
- 主图使用 1:1 稳定画幅，减少移动端缺图状态对首屏的吞噬；图片状态区分 `missing`、`error`、`loading`、`loaded`。
- 标题允许字内断行且不溢出；卖家、价格/币种、Offer、目的地配送与费用摘要有独立可识别边界。
- PDP 数量步进器、规格选项、Offer 分页继续保持至少 44px 触控尺寸；页面不产生水平溢出。

## 实现

- 共享 `Img` 增加可访问的缺图说明和机器可读图片状态；没有添加认证、库存、折扣、价格或物流事实。
- PDP 主图、标题、卖家、价格、Offer、目的地报价增加稳定语义标记，供视觉回归和辅助技术验收使用。
- PDP 主图容器、信息列和长标题增加 `min-width:0`、`overflow-wrap:anywhere`、紧凑响应式画幅和费用摘要边界。
- 新增 `pdp-visual-hierarchy.behavior.test.mjs` 组件契约测试。

## 验收命令与证据

组件契约：

```bash
node MAPstore/webfront/apps/shopfront/src/components/pdp-visual-hierarchy.behavior.test.mjs
```

Shopfront 类型检查：

```bash
cd MAPstore/webfront && npm run typecheck --workspace @map/shopfront
```

真实隔离 API + Chrome Playwright：

```bash
SHOPFRONT_T06_VERTICAL_ARTIFACT_DIR=/tmp/map-t03-pdp-visual-hierarchy-20260911 \\
node MAPstore/webfront/apps/shopfront/acceptance/t06-complete-vertical.runner.mjs
```

该 runner 使用真实隔离 Catalog、Order、Support、Platform ASGI 服务，不使用 `mock`、`route.fulfill`，不真实扣款、不部署；runner 和 harness 会自动申请空闲的 `127.0.0.1` 端口，并按进程组清理自身子进程。T06 纵切同时验证真实长标题、缺图占位、仓库静态资源有图加载、规格/精确 SKU、卖家上下文、目的地报价失败、1:1 画幅、`object-fit:contain`、可见控件 `>=44x44`、标题不溢出、无水平溢出和无 unexpected console/page error。Beta 的静态资源仅用于验证图片加载行为，不代表商品实拍或商品事实。

本次最终结果：组件视觉契约 `13/13` 通过，Shopfront `typecheck` 通过；修正后的真实 Chrome Playwright `70/70` 通过，覆盖 1440/390 的 Alpha 缺图长标题 PDP 与 Beta 有图 PDP。1:1 画幅、真实图片 `object-fit:contain`、真实标题/卖家/价格/配送摘要、可见控件 `>=44x44`、标题不溢出、水平溢出、runtime error 和 console error 全部通过。隔离 API 与 Shopfront 动态端口分别为 `64543` 与 `64542`，runner 已清理自身进程。

最终机器证据：`/tmp/map-t03-pdp-visual-hierarchy-20260911-final2/evidence.json`。

最终截图：

- `/tmp/map-t03-pdp-visual-hierarchy-20260911-final2/pdp-missing-long-1440.png`
- `/tmp/map-t03-pdp-visual-hierarchy-20260911-final2/pdp-missing-long-390.png`
- `/tmp/map-t03-pdp-visual-hierarchy-20260911-final2/pdp-real-image-1440.png`
- `/tmp/map-t03-pdp-visual-hierarchy-20260911-final2/pdp-real-image-390.png`

首次固定端口失败和首次动态端口有图路径失败仍保留为历史证据，不计入最终结果；最终 runner 不使用 `mock` 或 `route.fulfill`。

失败证据：`/tmp/map-t03-pdp-visual-hierarchy-20260911/harness.log`、`/tmp/map-t03-pdp-visual-hierarchy-20260911-retry/harness.log`。

## 结果边界

本地隔离浏览器证据只证明当前代码在隔离服务上的行为，不等价于生产部署、真实商品图片覆盖、真实支付或生产 provider 验收。
