# T03 Shopfront 搜索结果语义 P1（2026-09-11）

## 范围

本次只处理 Shopfront 搜索页和搜索结果组件：精确 SKU 查询返回 0 时，页面不能再把去掉查询条件的目录商品渲染成搜索结果。ERP、后端 Catalog、全局 consent、T02 acceptance runner 均不在范围内；ERP 仍是桌面网页版，Shopfront 买家页面验收 1440px/390px。

## 根因与修复

此前 `SearchPage` 在主搜索返回 `total=0` 后发起去掉 `q` 的第二次目录请求，却复用了搜索结果网格、原搜索词和“结果依据”文案，造成“结果计数为 0 但同一商品再次出现”的语义矛盾。

- 主搜索结果只来自带原始 URL 条件的真实搜索响应，并暴露独立的 `data-result-count`。
- 零结果保持搜索词、筛选条件和 URL，不把相关推荐计入结果区域。
- 相关推荐使用仅含分页/排序/币种的独立真实目录请求，不携带原搜索词、品牌或动态筛选；服务端 suggestions 也只在明确的相关推荐区域展示。
- 推荐卡不显示搜索命中依据，也不触发 `search_click` 搜索结果事件。
- 搜索错误、零结果、相关推荐分别使用 `data-status=error`、`data-search-state=empty`、`data-search-state=suggestions`，均有可恢复或可继续浏览的明确文案。

## 验收

- 首次真实诊断已确认：隔离 API 对 `q=T06V-RED-EXACT` 返回 `200`，页面真实 DOM 为零结果状态（无 `data-search-state="results"` 商品卡），同时展示服务端 `did_you_mean` 与相关推荐；没有生成截图，因为首次断言在首个 1440px case 处中止。该事实说明失败不是只看 HTTP 的假绿灯，也不是 locator/ready 未等待。
- 契约：`node MAPstore/webfront/apps/shopfront/src/lib/discovery.contract.mjs`。
- Shopfront typecheck：`npm run typecheck --workspace @map/shopfront --prefix MAPstore/webfront`。
- 真实隔离服务 + Chrome Playwright：`T03_SEARCH_ARTIFACT_DIR=/tmp/map-t03-search-results-20260911 node MAPstore/webfront/apps/shopfront/acceptance/t03-search-results.runner.mjs`。
- Playwright 覆盖 1440px/390px 的真实 SKU 查询零结果不冒充命中、真实商品查询命中、真正零结果、相关推荐隔离、URL 条件保持、真实 API 故障和重试恢复，并保存每个视口的截图；断言逐项记录后再汇总，不因单个 case 提前中止。
- 验收脚本只允许中断一次真实搜索请求来验证错误态，不使用 `route.fulfill`、业务 mock、假商品、真实扣款或部署。

最终结果：契约通过，Shopfront typecheck 通过，真实隔离 API + Chrome Playwright `38/38` 通过（1440px/390px 各覆盖 SKU 查询、商品命中、零结果、相关推荐隔离、错误→重试恢复和无横向溢出）；无运行时错误、无 unexpected console error。隔离 Catalog 对 `T06V-RED-EXACT` 的真实响应为 `200 + total=0`，该查询被验证为真实零结果且 fallback 未冒充搜索命中；真实商品名查询命中作为命中路径验证。六张截图为 `/tmp/map-t03-search-results-20260911/search-{exact,zero-with-suggestions,recovered}-{1440,390}.png`。

证据：`/tmp/map-t03-search-results-20260911/evidence.json`。
