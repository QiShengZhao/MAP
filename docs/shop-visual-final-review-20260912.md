# MAP Shop 视觉最终只读复核（2026-09-12）

## 复核范围与证据边界

本次只读取并检查以下已提供的截图与现有视觉报告：

- `/tmp/map-t03-sparse-discovery-final-20260912`
- `/tmp/map-t03-pdp-visual-hierarchy-final-20260911`
- `/tmp/map-t03-consent-ui-1789141695784`
- `/tmp/map-t03-cart-drawer-visual-final-20260911`
- `/private/tmp/map-t12-strict-final-20260911-v6`
- `docs/shop-visual-final-review-20260911.md`
- `docs/shop-visual-final-triage-20260911.md`
- `docs/shop-visual-sparse-discovery-20260912.md`

本报告只记录截图直接可见的事实。没有启动服务，没有改代码、测试或 README，也没有把行为测试、接口状态或生产部署状态转换成视觉结论。T03 截图由现有报告标注为真实隔离 API 验收；T12 截图包含 `Bound Product Two`、`Collection Merchant a`、`Foreign Product` 等验收夹具语气，因此仅作为隔离验收 UI 证据，不作为生产商家内容质量证据。T03 低数据量截图中明确写有 `Showing 1/2 live catalog item here`，这里把它视为低数据量状态，不视为假数据。

## 总结结论

主购物路径已经不再是“只有 demo 壳子”：首页视觉方向、英文缺图状态、搜索筛选标签、购物车抽屉边界和费用失败分层都有可见收口。但还不能称为视觉完全收口，仍有 3 类截图直接证明的演示感：

1. 390px 的偏好面板/固定购买条在部分路径仍贴着正文边界或覆盖导航，移动端安全区没有全路径一致。
2. 首页与搜索在 1440px 仍只展示 1-2 张卡并留下大块空白；已经有诚实的结束说明和下一步入口，但版式仍显得像低数据量演示态。
3. 搜索“精确 SKU”截图的查询是 `T06V-RED-EXACT`，页面同时显示 `0` 和 `No exact match for this search`；因此不能仅凭该截图确认精确搜索视觉状态已关闭。`search-recovered-390.png` 另有重复导航/搜索带叠在页面中部的可见异常，不能把它当作干净的移动视觉通过证据。

## 原 P1/P2 关闭矩阵

| 原问题 | 1440px 截图结论 | 390px 截图结论 | 当前判定 |
|---|---|---|---|
| 购物车抽屉混层 | 白色面板、深色 scrim、组卡和底部主按钮边界清楚 | 面板占满宽度，组卡、数量、组结账和底部主按钮分层清楚 | 已关闭 |
| 搜索筛选出现重复/无标签 `View all` | 零结果页显示 `Brand`、`Catalog currency`、`Minimum rating`、`Price range`、`Clear filters`、`Sort by` | 同样的字段标签和控件顺序可见 | 已关闭 |
| 英文页面混入中文缺图文案 | 首页、搜索、PDP 缺图均显示 `Product image unavailable` | PDP 与卡片缺图文案保持英文 | 已关闭 |
| PDP 缺图主视觉过大 | 标题、卖家、价格、目的地摘要和缺图状态同屏可见 | 缺图媒体收窄，标题、价格、目的地摘要和购买区可见 | 主要 P1 已关闭；移动端仍受固定条/偏好入口干扰 |
| 移动浮层遮挡正文 | 商家店铺截图中的偏好入口位于内容之外 | 商家店铺截图中的偏好入口已成为文档流安全栏 | 该商家页状态已关闭；全路径未关闭 |
| 低密度货架像未填充模板 | 仍可见 1-2 张卡与大片右侧空白 | 双列卡片、数量说明和继续浏览入口可见 | P2 部分关闭，稀疏版式仍存在 |
| 390px 长页面扫描效率 | 页脚和辅助信息占据较长纵向空间 | 首页、搜索、PDP、结账均为很长的纵向页面 | P2 仍存在，但截图不能证明滚动功能失败 |
| 辅助说明层级偏弱 | `Matches the product name`、`Catalog match` 等说明明显小且浅 | 移动端辅助文字进一步压缩 | P2 仍存在 |
| 精确 SKU 搜索状态 | 查询显示 `0` 与 `No exact match for this search` | 同样显示 `0` 与无精确匹配状态 | 截图不能证明已关闭，保留为待处理视觉/状态矛盾 |

## 分步截图复核

### 1. 首页与低密度货架

![首页 1440px](/tmp/map-t03-sparse-discovery-final-20260912/home-final/home-1440.png)

![首页 390px](/tmp/map-t03-sparse-discovery-final-20260912/home-final/home-390.png)

截图直接可见：

- 首页 1440px 的 hero 有明确的跨境商城标题、搜索入口、目的地选择和跨境配送说明，视觉主入口不是空白页。
- `New and noteworthy` 货架显示两张卡，一张有真实图片，一张显示 `Product image unavailable`；货架底部明确写出 `Showing 2 live catalog item here`，并提供 `Continue browsing`、`Explore merchants`。
- 1440px 货架右侧仍有大块未使用空间；这证明版式稀疏，不证明数据是假的。
- 390px 使用双列卡片，分类入口、货架结束说明和商家入口仍可见；页面纵向很长，页脚占据较大篇幅。
- 首页的分析偏好入口在 390px 位于 hero 前的独立文档流区域，截图中未压住 hero 标题或商品卡。

### 2. 搜索、筛选与推荐分区

![搜索零结果 1440px](/tmp/map-t03-sparse-discovery-final-20260912/search-final/search-zero-with-suggestions-1440.png)

![搜索零结果 390px](/tmp/map-t03-sparse-discovery-final-20260912/search-final/search-zero-with-suggestions-390.png)

![搜索恢复结果 1440px](/tmp/map-t03-sparse-discovery-final-20260912/search-final/search-recovered-1440.png)

截图直接可见：

- 零结果页已经把主搜索状态和 `Related suggestions` 分开，主状态写有 `No exact match for this search`，推荐区另有说明，且底部有 `Browse the catalog`、`Explore merchants`。
- 零结果页 1440px 的筛选字段均有可见归属：`Brand`、`Catalog currency`、`In stock only`、`Minimum rating`、`Price range`、`Clear filters`、`Sort by`；原先无归属的重复 `View all` 不再出现在截图中。
- 390px 筛选会换行，但字段仍能逐项识别，没有看到横向截断；推荐卡和结束说明完整可见。
- 恢复结果 1440px 只显示一张商品卡，底部写有 `Showing the 1 live catalog result here`，右侧仍有大片空白；这属于低数据量版式事实，不足以判定生产商品不足。
- `search-exact-1440.png` 和 `search-exact-390.png` 中查询为 `T06V-RED-EXACT`，结果计数为 `0`，主卡片区域显示 `No exact match for this search`。该截图与“精确 SKU 已命中”的命名/验收期待不一致，因此本复核不把精确搜索标为关闭。
- `search-recovered-390.png` 可见第二组顶部导航、搜索框和目的地栏叠在页面中部，且上方内容被切断；这张图作为截图状态异常保留，不用来证明移动搜索已通过，也不把它直接归因于生产 CSS。

### 3. PDP 缺图、有图与移动购买层级

![PDP 缺图 1440px](/tmp/map-t03-pdp-visual-hierarchy-final-20260911/pdp-missing-long-1440.png)

![PDP 缺图 390px](/tmp/map-t03-pdp-visual-hierarchy-final-20260911/pdp-missing-long-390.png)

![PDP 有图 390px](/tmp/map-t03-pdp-visual-hierarchy-final-20260911/pdp-real-image-390.png)

截图直接可见：

- 缺图状态明确写有 `Product image unavailable`，并保留真实商品标题、卖家、价格、目的地选择和库存/政策文案；没有用商品图替代缺图状态。
- 1440px 缺图页的长标题没有被截断，标题、卖家、价格和目的地费用入口位于首屏主要信息区。
- 390px 缺图媒体已明显收窄，标题、卖家和价格在媒体之后连续可读；有图商品则保留完整方形图片和商品主体。
- 390px 缺图截图中，`Analytics preferences` 入口紧贴 `MERCHANT-PROVIDED INFORMATION` 区域，固定购买条又横跨该信息区下沿；即使没有证据证明内容丢失，正文与辅助入口的视觉边界仍然拥挤。
- 390px 有图截图中，分析偏好入口、固定商品摘要条和商品信息区同样在首屏下沿连续出现；购买主按钮在固定摘要条和正文中各出现一次，层级可理解但略有重复感。

### 4. 同意状态与商家店铺

![商家店铺偏好 1440px](/tmp/map-t03-consent-ui-1789141695784/merchant-store-preferences-1440.png)

![商家店铺偏好 390px](/tmp/map-t03-consent-ui-1789141695784/merchant-store-preferences-390.png)

![同意初始态 390px](/tmp/map-t03-consent-ui-1789141695784/consent-initial-390.png)

截图直接可见：

- 商家店铺 1440px 和 390px 的 `分析偏好` 已成为顶部文档流安全栏，商品卡、标题和商家 hero 没有被该入口压住；这一条路径的原移动遮挡 P1 可视为关闭。
- 商家店铺 390px 在安全栏之后依次展示 hero、搜索、排序/分页、商品卡和页脚，商品卡标题没有被分析入口覆盖。
- 初始同意态 390px 的帮助面板占据页面上方，左侧还出现竖向的 `分析偏好` 窄栏；商品 hero 在面板之后仍可见，但该响应式布局比商家店铺安全栏更拥挤，不能与后者视为同一视觉实现。

### 5. 购物车抽屉

![购物车抽屉 1440px](/tmp/map-t03-cart-drawer-visual-final-20260911/cart-drawer-1440.png)

![购物车抽屉 390px](/tmp/map-t03-cart-drawer-visual-final-20260911/cart-drawer-390.png)

截图直接可见：

- 1440px 抽屉是右侧不透明白色面板，左侧页面统一变暗并失焦；面板边界清晰，商品组、金额和 `Review cart groups` 位于同一独立表面。
- 390px 抽屉占满视口宽度，`Your cart`、商品组卡、`Subtotal`、`Check out this group` 与底部 `Review cart groups` 的层级连续可读。
- 这两张截图不再显示原报告中“抽屉与原页面混层”的问题；购物车抽屉 P1 已关闭。

### 6. 费用状态与结账层级

![T12 1440px 结账失败状态](/private/tmp/map-t12-strict-final-20260911-v6/merchant-a-checkout-1440-failed.png)

![T12 390px 结账费用状态](/private/tmp/map-t12-strict-final-20260911-v6/merchant-b-checkout-390.png)

截图直接可见：

- 1440px 结账页把 `shipping not available for this region` 放在红色状态框，把“当前没有可用支付方式、订单尚未创建”放在黄色状态框，`Place order` 处于禁用视觉状态；失败原因不是藏在普通辅助文字里。
- 390px 结账摘要逐项展示 `Shipping & Delivery`、`Tax`、`Duty`、`Brokerage` 的状态/金额，并以黄色提示“税费和经纪费需要报价”，红色提示要求刷新报价，底部 `Place order` 仍为禁用状态。
- 费用错误、报价不完整和支付不可用在截图中形成红/黄/禁用三层视觉语义，费用状态本身不再像用“免费”占位。
- 但 390px 截图右上方的 `Help improve the shop` 同意面板悬浮在导航上方并覆盖导航区域；因此结账的费用层级已清楚，移动同意面板遮挡 P1 仍未全路径关闭。

## 仍然像 demo 的可见残留

### P1：移动同意/偏好层没有全路径统一

- 已关闭证据：商家店铺 1440/390 的 `merchant-store-preferences` 截图，偏好入口位于文档流安全栏。
- 未关闭证据：T12 `merchant-b-checkout-390.png` 中同意面板浮在页面上方，导航栏出现在面板后方；PDP 390 截图中偏好入口和固定购买条挤在正文信息边界。
- 这只证明移动视觉位置仍不一致，不推断同意接口、采集规则或焦点行为。

### P2：低数据量解释已补齐，但版式仍显空

- 首页 1440px 两张卡、搜索恢复 1440px 一张卡，均留下大块空白。
- 当前已经显示实时结果数量、结束提示、浏览目录和探索商家入口；因此不应通过复制卡片来填满空间，也不能因为数量少就把隔离数据称为假数据。
- 视觉问题是“低密度状态的版式仍像未填充模板”，不是“后端没有商品”或“数据造假”。

### P2：移动长页与辅助文字层级

- 390px 首页、搜索、PDP、商家店铺和结账截图都显示较长的页脚与纵向信息段落。
- 搜索结果下方的匹配理由、缺图说明旁的辅助文字和部分配送说明使用较浅较小的灰色；截图能证明视觉层级偏弱，但不能单凭截图判定 WCAG 对比度失败。

## 已关闭项清单

- 购物车抽屉 scrim/面板混层：关闭。
- 零结果筛选字段标签与重复 `View all`：关闭。
- 英文缺图 fallback 语言：关闭。
- PDP 缺图画幅与首屏信息压缩：主要关闭。
- 商家店铺页分析偏好入口遮挡商品内容：该页面状态关闭。
- 费用失败、税/关税/经纪费不完整和支付不可用的视觉分层：关闭。

## 未关闭或不能据此宣称关闭的项

- 移动同意/分析偏好入口在 PDP、结账等全路径的一致安全位置：未关闭。
- 精确 SKU 搜索截图的 `0 / No exact match` 状态：截图不能证明已关闭。
- 1440px 低密度货架与结果区的大片空白：P2 仍存在。
- 390px 长页面扫描负担和辅助文字层级：P2 仍存在。
- 生产真实商家内容、真实支付、真实物流、真实税务和生产部署：本次没有生产截图，不评级。

## 证据限制

- 截图不能证明键盘焦点、触控尺寸、接口幂等、跨标签同步、同意撤回是否正确，也不能证明生产环境行为。
- T12 的失败结账截图能证明页面如何呈现费用/支付失败，不证明真实支付 provider 已被调用。
- `search-recovered-390.png` 存在可见的重复导航带，作为异常截图保留；在没有重新截图的前提下，不把该异常归类为确定的生产布局 bug。
- 本报告没有使用未提供的新截图，也没有以代码、测试数字或隔离数据标签代替视觉证据。

## 当前工作树最终复现与修复（2026-09-12）

本轮只做了一次最终真实验收，使用动态端口的隔离 T06 API、Shopfront Vite 和 Chrome，视口为 390x844 与 1440x1100。旧 T12 截图未作为当前结论依据；验收未使用 mock 或 route.fulfill，未部署、未付款，也未修改 consent 采集规则、quote 或商品数据。

结果为 100/100 通过。390px 的 consent 面板位于顶部导航之后，偏好入口保持 44px，真实 checkout 表单和字段不被覆盖，PDP sticky purchase 在底部独立成层；1440px 复现出的偏好入口与 77px PDP sticky purchase 重叠已通过安全区 CSS 上移 77px 加 12px 间距关闭。面板标题聚焦、Escape 恢复入口焦点、水平溢出、runtime errors 和 unexpected console errors 均通过。

本轮唯一实现改动限制在 Shopfront marketplace.css 的 PDP sticky 安全区定位与 mobile consent 行内对齐，以及 analytics-consent-ui.contract.mjs 的安全区/聚焦契约。契约、PDP 视觉层级契约 13/13 和 Shopfront typecheck 均通过。

当前证据：[evidence.json](/tmp/map-t03-mobile-safe-area-current-20260912/evidence.json)

390px 截图：[PDP consent](/tmp/map-t03-mobile-safe-area-current-20260912/pdp-initial-consent-390.png)、[PDP preferences](/tmp/map-t03-mobile-safe-area-current-20260912/pdp-preferences-open-390.png)、[PDP sticky purchase](/tmp/map-t03-mobile-safe-area-current-20260912/pdp-sticky-purchase-390.png)、[Checkout preferences](/tmp/map-t03-mobile-safe-area-current-20260912/checkout-preferences-open-390.png)

1440px 截图：[PDP preferences](/tmp/map-t03-mobile-safe-area-current-20260912/pdp-preferences-open-1440.png)、[PDP sticky purchase](/tmp/map-t03-mobile-safe-area-current-20260912/pdp-sticky-purchase-1440.png)、[Checkout preferences](/tmp/map-t03-mobile-safe-area-current-20260912/checkout-preferences-open-1440.png)

本轮结论覆盖当前隔离服务和当前工作树的视觉、焦点与浏览器错误状态，不代表生产部署、真实支付、provider、税务或物流已验证；ERP 仍是桌面网页版，390px 仅属于 Shopfront 买家端。
