# 第九批：真实商家浏览与加购归属

## 目标与边界

在已本地验收的买家明确同意机制之上，将 product_view/add_to_cart 绑定到服务端确认的商品商家，并在商家经营漏斗展示真实计数。ERP 仅桌面网页版，买家商城保留手机浏览器。

本记录为实施范围，不是完成声明。不得将平台流量冒充商家数据；不可用旧事件不能回填猜测，浏览器事件不能作为支付、退款或 GMV 权威。

## 并行分工

- Terra 前端：现有商品详情与实际加购调用点接入版本化发送、主动同意门控、准确商品/SKU、动作幂等键；仅记录确认同意后的当前商品，不回放历史。
- Terra 后端：复用 Catalog/Platform 权威数据确认当前商品归属与有效商家，持久化事件时固化归属，拒绝客户端覆盖；新增迁移 0198（依赖 0197），按商家及 UTC 窗口聚合；显式处理 PostgreSQL RLS，排除无法归属历史与测试环境污染。
- Terra 验收：两个商家真实隔离服务，浏览/加购→事件落库→ERP 计数，包含拒绝/撤回、伪造归属、重复事件和商家隔离。
- 主线程：接口、迁移协调，README 与执行证据同步，受控启动与清理本地服务。

## Codex 提示词

在既有真实同意凭据基础上完成商家 product_view/add_to_cart 闭环。前端只报告真实用户行为与商品/SKU，不自行确定授权归属。服务端通过 Catalog 商品权威和 Platform 商家状态解析商家，存储写入时归属；客户端 seller/meta 不得覆盖，未知/下架/无法解析商品不能伪造商家数字。事件需幂等，同键不同载荷冲突；事件计数不冒称独立访客数。商家聚合按 UTC 半开窗口、正确环境、已同意可信事件统计，PostgreSQL RLS 与真实拆库必须成立。旧无归属事件排除并明确限制。支付退款继续使用服务端事实。以真实服务 Playwright 和实际数据库验收，不 mock API，不提交、推送或部署。同步根 README。

## 验收门槛

- A、B 商家有各自真实隔离测试商品，真实详情与加购产生对应行为。
- 未同意及撤回后不新增行为；已确认同意后当前行为被采集。
- A 店只见 A 店的可信行为，不能由客户端伪造 seller 字段改变归属。
- 同一事件重试不增加计数，同键不同事件不静默覆盖。
- 未知、下架和归属解析故障不填充估算值。
- 测试/历史无归属事件与商业数据保持明确边界；浏览器事件不改变订单金额。
- ERP 展示与实际事件聚合一致，失败时不把旧数据标作当前结果。

## 状态

开发进行中。begin_checkout/payment_redirect 等尚未具备可靠归属的阶段继续明确不可用，不能因为本批两种行为完成便宣称 T15 或全部开发规划完成。

## 前端子任务结果

Shopfront 已将 trackFunnel 接到版本化发送与真实同意门控，顶层上报 product_id/variant_id，每次真实动作使用独立 idempotency_key；不发送 shop/merchant 作为归属权威。商品详情等待当前商品与 granted 同时就绪，仅记录当前商品，不回放历史；加购沿用真实统一入口。

Terra 报告 track/consent/v1 契约、最小化 4 项、Shopfront typecheck/build 均退出 0。契约为受控传输夹具，不是实际 Catalog 归属或商家聚合验收。该结果只表示本批前端子任务完成，不表示 T15 完成。

## 后端初轮验收

主线程建立了仅监听 127.0.0.1:55439 的临时 PostgreSQL 15，数据目录 `/tmp/map-merchant-rls-qDGJv4`，不连接生产。Terra 已运行 consent、merchant_funnel、window、event_attribution、behavior_rls 定向测试：1 项通过，7 项因 merchant_funnel 缺少 set_tenant_context 导入产生 NameError。已向用户请求补齐导入后复验；当前不宣称 PostgreSQL RLS 或商家行为聚合通过。

用户已批准补齐 set_tenant_context 导入并继续验收，临时 PostgreSQL 已重新启动供定向测试。主线程预读真实浏览器脚本另发现三处验收问题：直接将 /store 拼在 /v1/shop/track 前、product_view 等待条件未区分 page_view、撤回前未重开分析偏好面板。已向用户请求集中修正，保留全部验收断言。

## 导入修复后的后端与迁移证据

Terra 已补齐 erp_internal_api.py 的 set_tenant_context 导入。consent、merchant_funnel、window、event_attribution、behavior_rls 定向测试共 9 passed、0 failed、0 skipped，完整命令退出 0。PostgreSQL RLS 项在真实 PostgreSQL 15 下运行，使用 NOSUPERUSER NOBYPASSRLS 角色与强制策略，验证商家过滤、伪造 meta 不改变归属列及查询后恢复入口 scope。该项只证明数据库与聚合层，不替代真实服务网格。

主线程新增并执行 test_merchant_attribution_migration.py：1 项通过、退出 0。在随机 PostgreSQL schema 实际执行 0198 两次，确认索引仅存在一份、历史事件 seller_tenant_id 保持 NULL，测试事务回滚清理。

真实浏览器脚本三处修正仍待用户确认，尚无本批浏览器闭环通过结论。

## 真实浏览器首轮

用户已批准并完成三处脚本修复（API origin、product_view 过滤、重开撤回面板）。真实隔离服务 Playwright 首轮 17 项通过，第 18 项失败：missing product 用例发送 null，但 FunnelTrackIn.product_id 定义为 str，未提供时默认空字符串；null 不等同于字段缺失。已请求拆分两个边界用例后重跑，未放宽断言或修改产品校验。证据 `/tmp/map-merchant-behavior-acceptance/evidence.json`，尚非整轮通过。

## 最终本地验收结果

用户批准后，缺失 product_id 用例改为省略字段（204、无事件）；null 另行验证为非法类型（422、无事件）。验收依照实际交互关闭加购后的购物车抽屉，再重开偏好面板撤回，不使用强制点击穿透模态遮罩。

真实隔离服务 Playwright 完整运行退出 0，21/21 项通过，无失败。证据 `/tmp/map-merchant-behavior-acceptance/evidence.json`；桌面 ERP 截图 `/tmp/map-merchant-behavior-acceptance/merchant-a-behavior.png`，主线程已查看。覆盖真实商品浏览和加购、ERP API 对应增量、跨店隔离、伪造 seller 无效、幂等重试与冲突、下架/未知/非营业商家商品排除、缺失与非法字段、撤回旧凭据无增量，以及桌面 ERP 显示。

运行入口：`merchant_behavior_local_harness.py`，Shopfront 5198 和 ERP 5197 均代理隔离 gateway 8197；`MERCHANT_BEHAVIOR_ORDER_DB` 指向本次 harness 输出目录的 order.db，`MAP_PLAYWRIGHT_MODULE` 指向本机 Playwright，执行 `node backend/tests/merchant_behavior_playwright.cjs`。复验使用临时隔离测试商品，不是生产商品或真实支付；计数以本轮前后增量判定，不把测试次数当业务指标。

已累计取得本批证据：真实浏览器 21 项；后端 9 项（含真实 PostgreSQL 普通角色强制 RLS）；0198 迁移 1 项；相关前端契约、类型检查和构建通过。

本批 product_view/add_to_cart 商家归属与聚合闭环已本地验收。begin_checkout/payment_redirect 归属、整体 T15 及其余规划任务并未据此标记完成；未提交、推送、部署或在生产执行迁移。
