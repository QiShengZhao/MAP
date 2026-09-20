# MAP Shop 最终视觉只读分诊

日期：2026-09-11  
审计标准：是否仍像 demo。  
范围：只检查用户指定的最新截图、对应 `evidence.json` 和 [shop-visual-direction-20260911.md](/Users/feifei/MAP/docs/shop-visual-direction-20260911.md)。未启动服务、未部署、未运行测试、未执行 Git；未修改代码、README、状态总表或测试。

## 结论

- 没有从截图直接证明的 P0。
- 仍有 6 个 P1 视觉问题，会明显削弱真实商城感：移动端浮层遮挡内容、购物车抽屉层级/对比度不足、搜索筛选出现无标签重复控件、英文页面出现中文缺图文案、PDP 缺图主视觉过度占位、商家目录显示重复验收 fixture 文案。
- 仍有 3 个 P2 问题：商品货架在宽屏下过 sparse、移动端长页面信息密度偏低、部分辅助信息过小或过淡。
- 视觉方向选定的首页 v2 素材裁切基本成立：桌面右侧图像、左侧文字区和移动端上下分区均清晰；当前主要问题已从“素材不好看”转为“真实内容密度和状态呈现仍像验收环境”。

## 2026-09-11 局部 P1 修复记录

本轮仅处理两个 Shopfront 组件级 P1：

- 缺图占位文案已使用现有 i18n，英文不再显示中文；缺图 `aria-label` 仍来自真实商品名，不生成假图。
- 筛选区控件已补齐唯一 `id` 与可见字段标签关系；评分/价格空选项改为 `Any rating`/`Any price`，清除动作改为 `Clear filters`，避免多个无上下文 `View all`。真实 URL 硬筛选参数写入逻辑未改。

本轮未触碰全局 CSS、浮层、搜索结果/推荐分区、PDP 尺寸布局、consent、cart、ERP 或后端。组件契约结果为 `1/1`、`13/13`、`13/13`，Shopfront typecheck 通过；真实动态端口 Chrome Playwright 的 T03 搜索脚本 `38/38`，T06 首页/PDP 纵切通过。英文 1440/390 截图和机器证据位于 `/tmp/map-t03-i18n-filters-final-20260911/` 与 `/tmp/map-t03-i18n-filters-pdp-final-20260911/`。

因此，本报告开头基线中的“英文页中文缺图 fallback”和“筛选行无字段 View all”已标记为已解决；本轮没有宣称移动浮层、购物车层级、稀疏内容等其他历史 P1/P2 已解决。生产部署、真实支付与生产数据仍未验证。

## 覆盖与健康度

| 步骤 | 1440 | 390 | 直接证据 | 当前健康度 |
|---|---|---|---|---|
| 首页 | 有 | 有 | [home-1440.png](/tmp/map-t03-pdp-visual-hierarchy-20260911-final2/home-1440.png)、[home-390.png](/tmp/map-t03-pdp-visual-hierarchy-20260911-final2/home-390.png) | P1：货架 sparse；P2：部分辅助信息密度 |
| 搜索 | 有 | 有 | [search-exact-1440.png](/tmp/map-t03-search-results-20260911/search-exact-1440.png)、[search-exact-390.png](/tmp/map-t03-search-results-20260911/search-exact-390.png)、[search-zero-with-suggestions-1440.png](/tmp/map-t03-search-results-20260911/search-zero-with-suggestions-1440.png)、[search-zero-with-suggestions-390.png](/tmp/map-t03-search-results-20260911/search-zero-with-suggestions-390.png)、[search-recovered-1440.png](/tmp/map-t03-search-results-20260911/search-recovered-1440.png)、[search-recovered-390.png](/tmp/map-t03-search-results-20260911/search-recovered-390.png) | P1：浮层/筛选歧义；P2：结果区 sparse |
| 列表/商家目录 | 有 | 有 | [merchant-directory-1440.png](/tmp/map-t02-merchant-directory-pagination-1789134277038/merchant-directory-1440.png)、[merchant-directory-390.png](/tmp/map-t02-merchant-directory-pagination-1789134277038/merchant-directory-390.png) | P1：验收 fixture 文案直接可见 |
| PDP | 有 | 有 | [pdp-missing-long-1440.png](/tmp/map-t03-pdp-visual-hierarchy-20260911-final2/pdp-missing-long-1440.png)、[pdp-missing-long-390.png](/tmp/map-t03-pdp-visual-hierarchy-20260911-final2/pdp-missing-long-390.png)、[pdp-real-image-1440.png](/tmp/map-t03-pdp-visual-hierarchy-20260911-final2/pdp-real-image-1440.png)、[pdp-real-image-390.png](/tmp/map-t03-pdp-visual-hierarchy-20260911-final2/pdp-real-image-390.png) | P1：缺图主视觉占位；P1：英文页中文 fallback 文案 |
| 店铺页 | 有 | 有 | [consent-initial-1440.png](/tmp/map-t03-consent-ui-focus-final-20260911/consent-initial-1440.png)、[consent-initial-390.png](/tmp/map-t03-consent-ui-focus-final-20260911/consent-initial-390.png)、[consent-1440.png](/tmp/map-t03-consent-ui-focus-final-20260911/consent-1440.png)、[consent-390.png](/tmp/map-t03-consent-ui-focus-final-20260911/consent-390.png) | P1：390 浮层压到商品标题 |
| 购物车 | 有 | 有 | [pdp-cart-1440.png](/tmp/map-t03-pdp-visual-hierarchy-20260911-final2/pdp-cart-1440.png)、[pdp-cart-390.png](/tmp/map-t03-pdp-visual-hierarchy-20260911-final2/pdp-cart-390.png) | P1：抽屉内容与 scrim 视觉混层 |
| Checkout | 无 | 无 | 指定目录没有 checkout 截图；[cart-provider evidence](/tmp/map-t02-cart-provider-focus-20260911/evidence.json) 只有行为索引且明确 `screenshots: []` | 不评级，不从行为证据推断视觉 |

## P1：必须进入下一轮视觉修复

### 1. 移动端浮层遮挡正文

这是最直接的“像 demo”信号之一：页面提供的辅助入口压住了页面本身的主要信息。

- [search-exact-390.png](/tmp/map-t03-search-results-20260911/search-exact-390.png)：右侧蓝色 Platform support 气泡压到“No exact match for this search”状态卡的标题区域。
- [search-zero-with-suggestions-390.png](/tmp/map-t03-search-results-20260911/search-zero-with-suggestions-390.png)：Analytics preferences 气泡压到 `MAP AI SHOPPING` 状态标签。
- [consent-390.png](/tmp/map-t03-consent-ui-focus-final-20260911/consent-390.png)：`分析偏好` 气泡与商品卡标题行发生视觉重叠。

结论：浮层不是单纯贴边问题，而是遮住状态标题或商品名。移动端应给浮层预留安全区，并在卡片/状态面板附近自动避让。

### 2. 购物车抽屉的层级和对比度不足

- [pdp-cart-1440.png](/tmp/map-t03-pdp-visual-hierarchy-20260911-final2/pdp-cart-1440.png)：打开购物车后，页面被 scrim 覆盖，但右侧购物车内容与背景、顶栏和原页面内容混在一起，`Your cart`、商品分组和结账按钮缺少清晰的抽屉边界。
- [pdp-cart-390.png](/tmp/map-t03-pdp-visual-hierarchy-20260911-final2/pdp-cart-390.png)：移动端同样出现半透明背景与购物车信息叠在一起的效果，用户难以一眼确认当前是在看 PDP 还是购物车。

结论：这是可见的交互状态视觉问题，不等同于购物车数据或 provider 功能失败。抽屉应成为明确的不透明表面，scrim 只能出现在抽屉后方，商品、金额和唯一主 CTA 需要形成独立层级。

### 3. 搜索筛选出现无标签的重复 `View all`

- [search-zero-with-suggestions-1440.png](/tmp/map-t03-search-results-20260911/search-zero-with-suggestions-1440.png)：筛选行在 `Price / View all` 后又出现一个没有字段标签的 `View all`，随后才是 `Default`。
- [search-zero-with-suggestions-390.png](/tmp/map-t03-search-results-20260911/search-zero-with-suggestions-390.png)：移动端同样保留了第二个无明确归属的 `View all`，使筛选顺序和作用不清楚。

结论：截图直接证明的是视觉语义冲突，不推断接口错误。每个控件必须有唯一字段标签；若该控件不是必要筛选，应从该状态移除。

### 4. 英文页面混入中文缺图文案

- [home-1440.png](/tmp/map-t03-pdp-visual-hierarchy-20260911-final2/home-1440.png)：英文首页的商品卡缺图占位显示 `暂无商品图片`。
- [search-exact-1440.png](/tmp/map-t03-search-results-20260911/search-exact-1440.png)：英文搜索页相关推荐卡也显示中文缺图文案。
- [pdp-missing-long-1440.png](/tmp/map-t03-pdp-visual-hierarchy-20260911-final2/pdp-missing-long-1440.png) 与 [pdp-missing-long-390.png](/tmp/map-t03-pdp-visual-hierarchy-20260911-final2/pdp-missing-long-390.png)：英文 PDP 的主视觉占位仍显示中文。

结论：这是截图可见的本地化矛盾，会让页面像未收口的 demo。缺图状态本身是诚实状态，不应通过生成图掩盖；应只统一 fallback 的语言、字号和文案层级。

### 5. PDP 缺图占据过大的主视觉面积（390px 路径最终验收）

- [pdp-missing-long-1440.png](/tmp/map-t03-pdp-visual-hierarchy-20260911-final2/pdp-missing-long-1440.png)：大面积浅色 patterned placeholder 占据首屏左半，真实商品信息集中在右侧，整体第一印象是空白画布而不是商品详情。
- [pdp-missing-long-390.png](/tmp/map-t03-pdp-visual-hierarchy-20260911-final2/pdp-missing-long-390.png)：移动端缺图区域加上 sticky purchase bar 后，真实标题、卖家和购买信息被推到更下面。

结论：这是纯视觉层级问题，不是要求伪造商品图片。代码已通过 PDP 专属 CSS 将包含 `[data-image-placeholder="true"]` 的媒体状态在桌面收敛为 `360–440px`、390px 收敛为 `160px`；390px 将真实配送/费用摘要排到价格之后、Offer 之前，并压缩仅缺图路径的间距，标题、卖家、价格、选项、费用和其他内容均保留；有图仍保持 1:1 与 `object-contain`。仓库无本地字体资源，已移除 Google Fonts 远程依赖，PDP 使用系统 fallback；runner 采用有界 4 秒字体等待，记录 `document.fonts.status`、失败字体请求与 computed `font-family`，不吞掉超时。契约 `13/13`、typecheck 已通过，字体等待阶段通过；最终真实 Chrome Playwright 仍在 390px 缺图 PDP 的目的地/费用摘要首屏断言失败，完整 evidence、font snapshot 和新截图目录为 `/tmp/map-t03-pdp-visual-hierarchy-font-stable-final-20260911/`，因此本 P1 不标记为最终通过。

### 6. 商家目录直接暴露验收 fixture 语气

- [merchant-directory-1440.png](/tmp/map-t02-merchant-directory-pagination-1789134277038/merchant-directory-1440.png)：大量卡片重复显示 `Directory Acceptance Merchant 00X`、`Isolated merchant directory pagination fixture; not production data.` 和 `在售 0 件商品`。
- [merchant-directory-390.png](/tmp/map-t02-merchant-directory-pagination-1789134277038/merchant-directory-390.png)：移动端重复内容被纵向堆叠，测试数据的感觉更强。

结论：截图直接证明该验收运行态有明显 demo/fixture 感；不据此断言生产数据被污染。若这些 fixture 只用于本地验收，应在视觉验收报告中隔离，避免把该画面当成商城真实内容质量；若进入可见环境，则必须替换为真实商家资料或明确的空态设计。

## P2：应排入视觉打磨

### 7. 宽屏货架右侧空白过大

- [home-1440.png](/tmp/map-t03-pdp-visual-hierarchy-20260911-final2/home-1440.png)：`New and noteworthy` 区域只有两张商品卡，右侧大片空白。
- [search-recovered-1440.png](/tmp/map-t03-search-results-20260911/search-recovered-1440.png)：恢复后的搜索结果只有一张卡，结果区大面积空白。
- [search-zero-with-suggestions-1440.png](/tmp/map-t03-search-results-20260911/search-zero-with-suggestions-1440.png)：相关推荐只有两张卡，剩余区域没有明确的 sparse/结束提示。

结论：这会让综合商城看起来像未填充的模板。由于截图来自隔离真实数据，不能推断生产商品量；可从布局上补足低密度状态的解释、下一步入口或更明确的空结果版式。

### 8. 390px 长页面的内容扫描效率偏低

- [home-390.png](/tmp/map-t03-pdp-visual-hierarchy-20260911-final2/home-390.png)、[pdp-real-image-390.png](/tmp/map-t03-pdp-visual-hierarchy-20260911-final2/pdp-real-image-390.png)、[merchant-directory-390.png](/tmp/map-t02-merchant-directory-pagination-1789134277038/merchant-directory-390.png)：页脚、帮助入口、商品信息和重复目录卡纵向展开很长；首屏后的主要任务需要持续滚动。

结论：截图能证明纵向长度和信息分组，但不能证明实际滚动性能或交互失败。优先压缩重复辅助信息、把购买/配送/卖家信息固定成清晰的移动信息顺序。

### 9. 辅助说明层级偏弱

- [search-recovered-1440.png](/tmp/map-t03-search-results-20260911/search-recovered-1440.png)：商品卡下方的 `Catalog name match` 说明字号小、对比度低，像调试信息。
- [home-1440.png](/tmp/map-t03-pdp-visual-hierarchy-20260911-final2/home-1440.png) 与 [pdp-missing-long-1440.png](/tmp/map-t03-pdp-visual-hierarchy-20260911-final2/pdp-missing-long-1440.png)：缺图占位和部分配送/政策说明使用很淡的灰色，主次关系不够稳定。

结论：不判定可访问性合规失败，只记录截图可见的视觉层级问题。用户可见的商品事实应与内部匹配说明明显区分。

## 功能失败与视觉问题的边界

### 截图中可见、但不应误报为功能失败的状态

- 搜索零结果明确显示 `No exact match for this search`，相关推荐也被单独标识；这是正确的真实状态呈现，不是“没有商品就算失败”。证据：[search evidence](/tmp/map-t03-search-results-20260911/evidence.json)。
- consent 初始态明确显示无法确认已保存偏好，并保持分析关闭；这是 fail-closed 的状态提示，不是遮挡型弹窗失败。证据：[consent evidence](/tmp/map-t03-consent-ui-focus-final-20260911/evidence.json)。
- PDP 缺图明确显示缺图，占位不应被替换成虚构商品图；问题只在于占位面积、语言和信息层级。
- 商家目录截图中的验收 fixture 文案是证据环境边界问题；不能仅凭它断言生产环境数据问题。

### 本次不下结论的功能项

- Checkout：指定证据目录没有 checkout 截图；不从 cart-provider 行为索引或页面代码推断 checkout 的视觉质量。
- 真实生产商家、支付、物流、税费、库存、部署状态：本次没有生产截图，全部不评级。
- 截图无法证明键盘焦点、触控尺寸、接口幂等、埋点同意或跨标签同步；这些属于行为/契约验收，不转写为视觉结论。

## 与视觉方向文档的对照

- “编辑型多品类陈列”在首页 hero 上成立：v2 素材表达跨境多品类，桌面文字区可读，390px 没有把标题压在图片上。
- “商品密集型目录”尚未在当前截图中完全成立：首页、搜索结果和缺图 PDP 都有明显稀疏或空白状态；这不一定是数据错误，但必须有设计化 sparse state。
- “生成图只用于营销/场景装饰”边界保持正确：当前 P1 不要求给真实商品补生成图，重点是 fallback 的语言与占位结构。
- ERP 不在本次截图清单中；本报告不对 ERP 桌面装修器或其买家移动预览下结论。

## 最终分诊摘要

| 优先级 | 数量 | 项目 |
|---|---:|---|
| P0 | 0 | 无截图直接证明的阻断级视觉问题 |
| P1 | 5 | 移动浮层遮挡、购物车混层、验收 fixture 直接可见，以及其他历史视觉问题 |
| P2 | 3 | 宽屏 sparse 货架、移动长页面扫描效率、辅助说明层级 |

本报告只描述截图直接可见事实，不把缺失截图、行为通过或隔离服务结果包装成视觉完成。

## T03 PDP 390px 缺图首屏最终验收（2026-09-11）

最终真实动态端口 Chrome Playwright `72/72` 通过。390px 缺图媒体阶段为 `120px`（`y=288..408`），真实标题为 `424..544.625`、卖家为 `552.625..586.625`、价格为 `598.625..650.625`、目的地/费用摘要为 `650.625..788.625`，全部进入 `390x844` 首屏；标题仍完整存在于 DOM 并保持可访问，规格与 Offer 未删除，只在信息顺序上后置。1440px 缺图与有图路径通过，有图仍保持 `1:1` 与 `object-contain`。

本轮 runner 对字体执行有界 4 秒等待，所有 `document.fonts.status` 为 `loaded`，失败字体请求为空，并记录了 PDP bounding boxes。全路径无横向溢出、runtime errors `0`、console errors `0`。新 evidence 与截图位于 `/tmp/map-t03-pdp-visual-hierarchy-final-20260911/`；未使用 mock/`route.fulfill`，未生成或伪造商品图，未部署、未扣款。
