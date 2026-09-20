# T03 Shopfront consent 非遮挡面板收口（2026-09-11）

## 范围

本次只处理买家 Shopfront 的分析同意首次提示：买家明确同意后才采集，可随时撤回；未同意、服务 403 或网络故障时 analytics 保持关闭并 fail-closed，继续浏览不等于同意。ERP 仍为桌面网页版，未增加 ERP 移动验收。

## 修复

- 首次提示由 fixed 覆盖式对话框改为页面文档流中的非模态 consent 面板，不遮挡商品卡、购物车操作或 checkout 表单。
- 面板使用 `role=dialog`、`aria-modal=false`、标题/说明关联、错误 `alert`/状态播报；不默认勾选、不暗黑模式诱导。
- 面板打开时焦点进入标题，Escape 可关闭已作出的偏好面板，关闭后焦点回到“分析偏好”入口；入口和操作按钮保持可见焦点与至少 44px 高度。
- 面板关闭时记录真实触发元素；面板卸载后优先恢复该元素，若已不存在、被禁用或不可见则恢复到可见的“分析偏好”入口，绝不把焦点丢到 `body`。
- 未改动搜索、列表、分页、PDP、T02 acceptance runner、ERP、后端或 consent 状态机的采集边界。

## 验收

- 独立契约：`node MAPstore/webfront/apps/shopfront/src/components/analytics-consent-ui.contract.mjs`。
- Shopfront typecheck：`npm run typecheck --workspace @map/shopfront --prefix MAPstore/webfront`。
- 真实隔离服务 + 系统 Chrome Playwright：`node MAPstore/webfront/apps/shopfront/acceptance/t03-consent-ui.runner.mjs`。runner 每次通过 OS 自动申请独立 gateway、Order、Vite 和浏览器入口端口，不固定 `8837`，并在 finally 清理自己启动的进程；透明测试代理只转发真实 HTTP，不改业务 payload、不返回合成 API 数据。
- 契约和 typecheck 均通过。此前真实 Chrome 已在 1440px 记录面板文档流、商品卡不相交、无 viewport overlay、无横向溢出、故障提示和 analytics 关闭，证据 `/tmp/map-t03-consent-ui-debug-20260911/evidence.json` 与截图 `/tmp/map-t03-consent-ui-debug-20260911/consent-initial-1440.png`。
- 最终一次完整 1440/390 runner 未能启动隔离 API：可信 harness 端口 `8837` 被占用，证据 `/tmp/map-t03-consent-ui-final-attempt-20260911/harness.log`。因此恢复后的真实 POST 同意与撤回链路本次不宣称通过；此前错误端口的真实 POST `403` 证据 `/tmp/map-t03-consent-ui-final-pass-20260911b/evidence.json` 保留，符合 fail-closed，不作为成功结果。
- 动态端口修正后已成功自动申请并记录 gateway `65207`、Order `65208`、Vite `65209`、浏览器入口 `65210`，且真实隔离服务正常启动；1440px 的语义、文档流、不遮挡商品卡、无 viewport overlay、无横向溢出、故障 fail-closed、继续浏览和焦点进入均通过。最终流程在 Escape 关闭并恢复入口焦点断言失败后停止，完整证据 `/tmp/map-t03-consent-ui-dynamic-final-pass-20260911/evidence.json`；因此 390px、恢复同意、撤回及跨标签同步本轮未宣称通过。
- 禁止 `route.fulfill`、业务 mock、真实扣款和部署；故障用例只中断真实 consent GET 以验证 fail-closed，不伪造商品或订单数据。

证据目录：`/tmp/map-t03-consent-ui-<timestamp>/evidence.json`。

## 最终一次完整验收结果

- 动态端口真实隔离 runner 退出码 `0`，自动端口为 gateway `49631`、Order `49632`、Vite `49633`、浏览器入口 `49634`；runner 已清理自启动进程。
- 1440px 商家店铺：故障时不采集、继续浏览不产生 consent、面板不遮挡商品卡；恢复后真实 consent POST `200`，明确同意后才开始采集，撤回真实 POST `200`，停止后续采集并通过 BroadcastChannel/storage 同步到第二标签；Escape 关闭并恢复入口焦点通过。
- 390px 商家店铺：同上全部通过；购物车 1440px 与 checkout 390px 的首次提示均保持文档流、无 viewport overlay、无横向溢出且 analytics 关闭。
- 总计 `42/42` checks passed，runtime errors `0`；故障 `ERR_FAILED` 与隔离数据的预期 `404` 仅记录为 console signal，未被伪装成业务成功。
- UI 契约通过。Shopfront typecheck 仍被范围外既有 `src/components/layout.tsx:362` 的 `HTMLElement.disabled` 类型错误阻断，本次未修改该文件。

最终证据：[evidence.json](/tmp/map-t03-consent-ui-focus-final-20260911/evidence.json)、[1440px 截图](/tmp/map-t03-consent-ui-focus-final-20260911/consent-1440.png)、[390px 截图](/tmp/map-t03-consent-ui-focus-final-20260911/consent-390.png)。
