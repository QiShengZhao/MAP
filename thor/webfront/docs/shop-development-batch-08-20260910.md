# 第八批：商家漏斗收尾与买家分析同意

## 已有验收证据

- 商家漏斗刷新及错误期间隐藏旧金额，重试成功恢复真实数据。
- 真实本地服务 Playwright：16 项通过，证据 `/tmp/map-merchant-funnel-acceptance/evidence.json`。
- 本地前端回归：15/15 组通过，报告 `/tmp/map-shop-frontend-regression-20260910-funnel-fix.json`。
- 上述结果不包含生产部署或真实支付。

## 用户确定的规则

买家明确同意后才采集可选行为分析，可随时撤回。不预选同意，不以分析同意作为购物或下单前提。

## 当前并行实施范围

- Terra 后端：Order 所属同意凭据、0197 迁移、同源 HttpOnly cookie、GET/POST analytics-consent、track 服务端授权、撤回旧凭据失效及后端测试。
- Terra Shopfront：真实服务端同意状态、同意/拒绝/撤回入口、未知或请求失败时关闭采集、跨标签同步，保留数据最小化。
- Terra 验收：隔离真实服务 Playwright，覆盖同意前不采集、授权后落库、撤回与旧凭据、跨标签和失败态。
- 主线程：接口和迁移协调、文档同步、整合证据。

## 执行提示词

实现买家可选分析的明确同意闭环。服务端持久化凭据是授权依据，不信任客户端 granted，不保留 legacy 绕过。未知、拒绝、撤回和校验失败均关闭可选采集；不把客户端事件当支付或退款事实。撤回后旧 token 不得重新授权。前端保留平等可见的拒绝与撤回入口，不干扰购物。使用实际服务和隔离数据库完成 Playwright 验收，禁止假接口或生产支付。同步根 README，区分已实现、已验收与未完成范围。ERP 仅桌面网页版。

## 完成边界

分析同意当前处于开发中。商家绑定的浏览/加购聚合仍须另行完成真实数据归属和验收；不得将本批同意机制或已有订单金额聚合宣称为整个 T15 完成。未经授权不提交、推送或部署。

## 实施进度补充

Shopfront 已新增 `state/analytics-consent.ts` 与 `components/AnalyticsConsentPreferences.tsx`，接入 App 和分析发送路径。入口为“分析偏好”，可选择“同意分析”或“拒绝分析”。真实服务验收脚本为 `backend/tests/shop_analytics_consent_playwright.cjs`，配套独立 harness，尚未运行。

前端 consent contract 断言通过，但其 Node 进程因 BroadcastChannel 句柄未退出，串行的最小化/v1 契约及类型检查尚未完成。已向用户报告浏览器环境守卫修复并请求确认；不得将断言通过等同于完整命令通过。后端与真实浏览器验收准备继续推进。

数据库接线：`backend/app/infra/db_bindings.py` 将 `shop_analytics_consent_receipts` 归属 Order，与事件写入同域。迁移 `0197` 依赖 `0196`，尚未部署；降级禁止删除同意/撤回凭据。真实服务验收继续进行。

## 初轮真实浏览器结果

- 当前源码 Shopfront build 通过。
- 默认不采集 3 项通过，合法 Origin 授权 POST 返回 200。
- 验收脚本的 Origin 读取方式错误，中止完整流程；需要使用 `request.allHeaders()`，已报告并请求修复确认。
- 证据：`/tmp/map-shop-analytics-consent-acceptance/evidence.json`。未将初轮结果扩展为撤回、跨标签或全链路通过。
- 验收临时服务和隔离数据库已清理。

## 修复授权与恢复验收

用户已明确回复“允许修复并继续验收”。保留并复核 Origin 脚本修正，修复 Node 非浏览器环境 BroadcastChannel 句柄问题，重新执行相关契约及真实服务浏览器验收。不包含提交、推送或部署授权。

后端同意及新增安全边界测试已通过 11 项：`PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -m pytest -q --no-cov backend/tests/test_shop_analytics_consent.py backend/tests/test_shop_analytics_consent_boundaries.py`。覆盖来源拒绝、伪造转发头、未知 token、legacy 绕过阻断、Cookie 属性及撤回重新授权。该结果不是生产或完整浏览器验收。

## 本轮修复及复验结果

- Node BroadcastChannel 浏览器环境守卫修复后，consent/v1 契约、最小化 4 项、Shopfront 类型检查及 build 均退出 0。
- 通过审批启动仅监听 127.0.0.1 的隔离服务；请求 Origin、响应 Set-Cookie 改用 allHeaders 后，浏览器前 6 项通过，包括默认不采集、HttpOnly Cookie 与真实 receipt 落库。
- 第 7 项失败：同意后整页导航没有 track 及事件落库。PageViewTracker 仅在 pathname 变化时运行，先于异步同意 GET 完成，确认 granted 后没有再触发。不得用仅成功授权的结果代替已可采集。
- 已向用户报告并请求修复：服务端确认同意后仅记录当前页一次，不补采历史、不重复计数。撤回/跨标签后续检查尚未执行。

用户已明确确认 page_view 漏记修复及继续验收。实施约束：确认 granted 后仅记录当前页面一次，禁止历史回放与重渲染重复计数；完成后重新运行撤回、跨标签和旧凭据真实验收。

## 同意闭环最终本地验收

此前 Node 句柄、Playwright 安全头读取和同意加载导致的当前页漏记问题均已按用户批准范围修复。

- 桌面真实服务 Playwright：16/16 项，退出 0。证据 `/tmp/map-shop-analytics-consent-acceptance/evidence.json`。
- 商城手机视口 390x844：7/7 项，退出 0。证据 `/tmp/map-shop-analytics-consent-mobile/evidence.json`；截图 `mobile-choice.png`、`mobile-withdrawn.png`，主线程已查看选择界面截图。
- 后端同意及安全边界：11 项通过。
- 页面浏览门控/去重、consent/v1 契约、最小化 4 项、Shopfront typecheck/build：退出 0。
- 真实浏览器使用本轮临时隔离 SQLite、实际服务处理器、Vite → Platform gateway，不伪造 API 响应；请求失败采用网络中断注入，不产生真实支付。
- 实际通过：未知不采集、不创建分析会话；真实同意 receipt 与事件落库；跨标签撤回；撤回后旧 cookie 无新事件；跨源写入拒绝；拒绝及 GET/POST 失败保持购物可用且不采集。

复现入口：先从仓库根执行 `TMPDIR=/tmp PYTHONPATH=backend:. /tmp/map-shop-delivery-20260910-venv/bin/python -u backend/tests/shop_analytics_consent_local_harness.py`，再于 `MAPstore/webfront` 执行 `VITE_API_TARGET=http://127.0.0.1:8197 VITE_USE_MOCK=0 npm run dev --workspace=@map/shopfront -- --host 127.0.0.1 --port 5198 --strictPort`。使用 harness 输出的实际临时路径设置 `CONSENT_RECEIPT_DB` 和 `CONSENT_EVENT_DB` 为其中的 `order.db`，表名分别为 `shop_analytics_consent_receipts` 和 `analytics_events`，通过 `MAP_PLAYWRIGHT_MODULE` 指定本机 Playwright 后运行 `backend/tests/shop_analytics_consent_playwright.cjs`。手机专项入口为 `backend/tests/shop_analytics_consent_mobile_playwright.cjs`。

状态：本批买家同意闭环已本地验收。尚未部署迁移或生产发布；商家归属明确的浏览/加购聚合仍未完成，不以平台总量补齐。T00-T17 整体目标继续保留。
