# 四线并行开发执行单

日期：2026-09-11。以完整开发规划 T00-T17 为准，本表只管理当前四条工作线，不代表整体完成比例。

| 工作线 | 负责人 | 实际开发目标 | 交付门槛 | 当前状态 |
| --- | --- | --- | --- | --- |
| T07 店铺模板 | Luna / Hubble | 商品密集、品牌展示、活动促销三套受控预设接入现有装修和买家渲染 | 真实选择、编辑、保存、发布；商品/身份不伪造；桌面及买家移动端证据 | 代码与 2 项测试通过；真实选择/保存/预览/发布及买家 1440/390 Playwright 22/22 通过 |
| T11 Offer 治理 | Luna / Aristotle/Feynman | 核对并补审核历史、分页及批量校验中确实缺失的可操作闭环 | 精确 SKU、快照冲突、权限隔离与真实管理动作；不重建已有能力 | 前后端及组件检查通过；真实隔离 API + Shopfront Playwright 9/9 通过，无 mock |
| T13 订单退款 | Luna / Kant | 修复已报告验收夹具问题，完成真实订单退款状态和现有售后入口 | 申请与已验证退款分开、归属隔离、金额币种正确、多包裹事实；不伪造支付提供商结果 | `pending/approved/rejected` 可访问状态与失败恢复已完成，组件 5 项及桌面/390px 真实买家 Playwright 通过 |
| T14 ERP 运营待办 | Luna / Zeno | 先收齐类目映射浏览器验收，再补真实待发货/库存/售后/发布事实入口的实际缺口 | ERP 仅桌面、入口可操作、错误不伪装零、两商家隔离 | 待发货与低库存真实 RPC 已接入，后端 8 项、typecheck、两商家桌面 Playwright 通过；类目映射删除后空态缺陷修复中 |
| T09 保存搜索 | 主代理 | 登录买家服务端持久化查询条件与目的地，补齐归属、分页、恢复、幂等和故障边界 | PostgreSQL/RLS、真实 Shopfront 1440/390、匿名不伪装、无 mock/route.fulfill | 后端 SQLite `1 passed`、PostgreSQL `1 passed`、Shopfront typecheck 通过；真实 Chrome `15/15` 通过，最终证据 `/private/tmp/map-t09-saved-search-1789127526340/evidence.json` |
| T17 上线前安全/可观测性门禁 | 主代理 | request_id、结构化错误、健康/就绪、既有审计关联 | 真实服务测试与浏览器证据；不部署、不扣款、不提交 git | 本轮完成纵切，Shopfront 1440/390，ERP 仅桌面 1440 |

T17 最终验收：`.venv-test/bin/python -m pytest -q -o addopts='' backend/tests/test_t17_observability_contract.py` 为 `2 passed`；`npm run typecheck --workspace @map/erp` 退出 0；`.venv-test/bin/python backend/tests/t17_observability_real_harness.py` 退出 0，真实平台 `/healthz` 和 `/readyz` 均 200，真实商城写请求在 Catalog 不可用时返回结构化 503，Playwright Shopfront 1440/390 与 ERP 桌面 1440 共 `36 checks` 通过，包含 API/入口安全响应头和本地无 HSTS 断言。最终证据 `/private/tmp/map-t17-observability/evidence.json`，首轮失败证据保留在同目录 `evidence-first-failure.json`、`evidence-second-failure.json`、`evidence-third-failure.json`、`evidence-fourth-failure.json`；本轮未部署、未扣款、未提交 git。

T17 安全响应头纵切已补齐：脱敏错误响应不泄漏 traceback、数据库 DSN、JWT、secret 或内部路径；本地 HTTP 不发 HSTS；Shopfront/ERP Vite 入口提供 `nosniff`、CSP、`X-Frame-Options`、Referrer-Policy；preview frame 成功响应继续使用显式同源/allowlist CSP，不恢复全局嵌入。真实 Playwright 逐项检查 Shopfront 1440/390、ERP 桌面 1440 和 API 错误响应头。专属测试为 `backend/tests/test_t17_security_headers.py`，浏览器证据继续写入 `/private/tmp/map-t17-observability/`。

T17 性能与构建纵切已加入可复现门禁：`backend/tests/t17_performance_real_harness.py` 先执行真实 `npm run build`，再用构建产物 preview 和真实平台服务运行 `backend/tests/t17_performance_gate.mjs`。本地 gate 仅约束无 source map、无重复 JS/CSS chunk、JS ≤ 250 KiB、CSS ≤ 150 KiB、单图 ≤ 5 MiB、可获得时 LCP ≤ 4s、CLS ≤ 0.25、单页长任务 ≤ 2.5s，并检查首页 hero `fetchpriority=high`；这些是本地基线，不是生产 SLA。覆盖 Shopfront 首页/搜索/商品/店铺 1440/390 与 ERP 桌面 1440，报告 `/private/tmp/map-t17-performance/evidence.json`。
T17 性能最终基线：真实 build 和构建产物 gate 共 `48` 项通过，Shopfront 四条路径分别在 1440/390 采集，ERP `/erp/` 桌面采集；共 `9` 张截图。构建产物 Shopfront 最大 JS `171666 B`、CSS `82053 B`、最大图片 `1994490 B`，ERP 最大 JS `172105 B`、CSS `37519 B`、最大图片 `24555 B`；无 source map、无重复 JS/CSS chunk。浏览器最大 LCP `112 ms`、最大 CLS `0.1043`、长任务均为 `0 ms`；Shopfront 首页 hero 桌面和 390 均为 `fetchpriority=high`。证据 `/private/tmp/map-t17-performance/evidence.json`，本地服务与 preview 已清理，结果不代表生产 SLA。

错误脱敏补充门禁：安全业务错误保留 `reason/path`，但 detail 不复制任意字典字段；validation issues 仅保留 `type/loc/msg`，明确不包含 `input/ctx`。测试覆盖 DSN、JWT、敏感字段、内部绝对路径和带敏感输入的 Pydantic 校验失败。

T17 发布准备迁移/回滚纵切已落地：backend/scripts/t17_migration_release_gate.py 以真实本机 PostgreSQL 随机 schema 盘点并执行 0198 -> 0199 -> 0200 -> 0201 -> 0202 -> 0203/0203b -> 0204，检查两分支表、列、索引、约束、触发器和旧状态数据；另行真实执行 `0203b -> 0202`、`0201 -> 0199`，并完成 custom pg_dump/pg_restore 恢复复验。0203 身份治理 downgrade 保持 fail-closed，0204 为 merge-only；0192 重复加列问题已以条件检查修复并通过空库/旧状态路径。机器 manifest `/private/tmp/map-t17-migration-release-20260911/release-manifest.json`，runbook `docs/t17-migration-release-20260911.md`；本轮不部署、不删除真实数据、不声称有生产备份。

T17 迁移 gate 最终实测：退出码 0，manifest gate_passed=true；fresh base->0204、旧 0191->head、0203/0203b 两分支对象检查、0203b->0202、0201->0199、head downgrade fail-closed、custom dump/restore 及恢复后关键对象复验全部通过。缺少显式 T17_MIGRATION_DATABASE_URL 的负向运行退出码 1 且 gate_passed=false。最终 dump、restore-list、restore-log 和 release-manifest 均保留在 /private/tmp/map-t17-migration-release-20260911/；没有生产备份、部署或真实环境删除。

## 集成约束

- 主代理拥有 README、统一 runner 和共享类型/翻译的集成；代理提交精确依赖需求，避免并发覆盖。
- 每线先确认已有实现，列出文件范围；缺验收证据不自动判定缺代码。
- 复用已选视觉方向；缺失且适合生成的营销资产使用 imagegen，真实商品图不由生成图替代。
- 测试数据只用于显式隔离环境；源码契约、组件夹具、真实服务、PostgreSQL 与生产证据分别标注。
- 不提交、不推送、不部署，不进行真实扣款或对外消息。上一轮推送的 4f070bc 不包含本轮未提交改动。
- 首页组件测试和三套店铺预设测试已接入 runner，预计 32 组；最近完整执行结果是 30/30，新版本结果待执行。
- T11 首次专属 Playwright 因 `5898` 服务未启动而连接失败，尚未进入业务断言；已要求补建并启动真实隔离服务继续验收，原失败证据保留。
- 平台类目映射真实 DELETE 后 GET 仍非空，已排除纯 UI 空态问题；后端事务/读写路径/隔离夹具种子正在定位，未通过前不计入 T09 完成。
- 平台类目映射根因已定位为 PUT 产生重复行；现改为按平台类目和商家租户原地更新。后端 2 项及真实 Playwright 均通过，最终 DELETE 后数据库计数为 0；旧失败证据保留。
- T08 已补键盘快捷排序、边界禁用、列表位置语义和 live 播报；行为 2/2、ERP typecheck、真实 Playwright 8/8 与真实草稿保存通过。专属测试已接入 runner，预计 33 组。
- T08 草稿可靠性纵切新增按页面隔离的本地脏草稿恢复，并提供刷新后的“保留本地编辑/加载服务端版本”选择；未知模块在预设和编辑操作中保留原配置且不可修改/删除。专属状态夹具测试 2/2、ERP typecheck 通过；自包含真实 harness 使用隔离 SQLite、真实 API `18208`、Vite `15208` 与 Chrome 绝对 runtime，最终 Playwright `9` 项通过，覆盖 GET/PUT、刷新恢复、409 不覆盖、未知配置保留及 ERP 桌面/买家移动预览；预期 `404/422/409` 单列，无未预期 runtime/console 错误。证据 `/private/tmp/map-t08-draft-reliability-final-20260911.json`。
- T12 真实报价浏览器链路完成，6 次真实请求覆盖目的地、SKU、数量、购物车、结账和移动刷新，桌面/390px 均通过；0 运费仅在真实免邮门槛下出现。
- T09 品牌筛选闭环完成，服务端过滤先于计数/分页，URL 可分享且空结果可恢复；后端 3 项及真实 Playwright 48/48 通过，同时修复 SQLite 复合条件和缺失价格参数问题。
- T12 补齐目录原币种、实际支付币种及未知费用边界；报价失败隐藏旧值并阻止下单，最新真实 Playwright 7 次报价请求通过。
- T14 新增真实退款/退货申请售后待办 RPC，后端 27 项和 ERP 桌面 Playwright 23 项通过，两商家隔离有效。
- T05/T08 未知模块在编辑器保留配置并解释不可编辑原因，买家端 fail-closed；行为测试及真实 Playwright 5/5 通过。
- 集成复验：类目映射与售后待办后端合并测试 5/5；统一前端 runner 36/36、两端 typecheck/build 通过。共享图片组件仍有 `fetchPriority` React 警告，进入下一轮修复。
- T02/T06 图片组件原生优先级属性、尺寸和无图可访问性已修复，组件测试与 typecheck 通过；首页真实脚本受分析同意 403 前置阻断，待复验。
- T09 动态类目属性筛选完成，真实数据服务端先过滤再分页，桌面/移动 Playwright 通过。
- T12 DE 不可配送、切回 CA 重报价及 Arabic RTL 闭环通过，共 11 次真实报价请求。
- T14 售后待办真实深链完成，两商家 Playwright 34 项通过；退货列表/审批 API 仍是后续开发范围。
- T09 在随机 PostgreSQL schema 以 15,000 条数据验证查询计划与租户隔离，表达式索引、Alembic 升降级和清理均通过。
- T14 退货列表与审批 API 已补齐，后端 4 项及两商家真实 Playwright 37 项通过，原“仅上下文入口”边界已解除。
- 集成门禁经品牌契约顺序无关修正后为 40/40，双方 typecheck/build 通过；结果是本地证据，不代表生产部署。
- T02 键盘焦点、44px 触控、长文本/RTL 与 reduced-motion 真实验收 16/16 通过；行为测试已接入 runner，预计 41 组。
- T11 审核原因、完整快照和 PostgreSQL 不可变审计触发器完成，API、随机 PG 与真实平台管理 Playwright 均通过。
- T09 保存搜索纵切已完成：新增 Catalog `shop_saved_searches` 表、租户/账号范围唯一键与 PostgreSQL RLS；登录买家保存查询、类目、品牌、动态属性、币种、库存、评分、价格和目的地，稳定分页并支持重复幂等、重命名、幂等删除。Shopfront 登录态走真实 API，刷新/新标签恢复；匿名不显示账号保存结果，服务故障明确提示且不显示本机替代数据。SQLite 后端 `1 passed`、随机 PostgreSQL `1 passed`、Shopfront typecheck 通过；自包含命令 `node backend/tests/saved_searches_runner.mjs` 启动真实 API/Vite/Chrome，1440/390、两账号隔离、匿名态和 API 停止故障态最终 `15/15` 通过。最终证据 `/private/tmp/map-t09-saved-search-1789127526340/evidence.json`；runner 目录初始化与前置断言修正前的失败证据仍保留在 `/private/tmp/map-t09-saved-search-1789127295344/`、`/private/tmp/map-t09-saved-search-1789127384234/`，未使用 mock、`route.fulfill`、部署或提交 git。
- T13 支付核验五态与购物车保护已实现、契约通过；真实浏览器仍在复验，暂不计作端到端完成。
- T03 响应式 AVIF、srcset/sizes 与机器资产台账完成，真实 Chrome 14/14；未生成商品图。
- T04 内容 API 不再把故障伪装为空数据，真实服务 200→502→200 与恢复空态通过。
- T14 平台售后审核队列完成，后端、权限与真实 Playwright 通过；没有持久化争议实体，因此未虚构争议数据。
- T13 原验收进程 Chrome SIGABRT，五态实现与契约通过但真实浏览器仍未完成，已交由同机可成功启动 Chrome 的工作线接管。
- T04 评价接口、评分摘要和 pending 评价数据边界完成，UGC 后端与真实故障恢复通过。
- T04 店铺商品与集合不再误用 Demo fallback，畸形/fallback 响应 fail-closed，租户隔离、下架隐藏、空态与故障恢复真实验收通过。
- T14 平台退货 approve、退款 reject、非法 409 与成功审计闭环完成，真实 Chrome 20 项通过。
- T14 平台商品评价审核完成，真实跨商家分页、发布/拒绝、409、403 与审计经 Chrome 14 项验证。
- T14 商品评价已购事实改由 Order RPC 验证，未支付/他人/跨租户/RPC 异常均不误标；真实 Chrome 18 项通过，未混用不存在的商家服务评价模型。
- T16 内容治理复用真实 journal 与精确商品/SKU 关联，草稿提交、平台发布/拒绝/撤下、跨租户、409、来源审计及下架不可购买经后端和真实 Chrome 16/16 验证。
- T15 服务端支付/退款事实、市场/商家/时间过滤、按币种 GMV/退款/净额和重复回执去重通过随机 PG；ERP 页面因服务未启动尚待真实验收。
- T13 五态 React 挂载 4/4 通过并接入 runner；真实 Chrome 已启动，但 guest lookup 未发出，仍在定位初始化/路由状态。
- T13 真实 HTTP 已覆盖 pending/404/no_access/retry/390px，并确认 paid 响应返回；confirmed 未出现且 timeout unknown 不稳定，已进入业务响应映射与状态竞态修复。
- T13 已统一 guest `order_status` 与会员 `status`，修复 confirmed 与重试竞态，组件 4/4 和契约通过；自包含真实 Chrome runner 正在复验。
- T13 自包含真实 Chrome 已通过五态、真实 404/503/重试/paid、confirmed 唯一消费及 1440/390，原真实验收阻塞已解除。
- T13 价格/币种变化确认、购物车身份与报价重建、库存/商品/SKU失效阻断完成，契约及真实五态回归通过。
- T06 双商家、精确 SKU/Offer、卖家链接、失效 SKU 与报价失败的真实 1440/390 浏览器验收已通过。
- T07 店内分类与真实 CMS 关于/政策/联系入口代码完成，行为 3/3；ShopPage 查询适配已通过 Shopfront typecheck。三商家隔离真实 Chrome v17 为 14/14，覆盖 A CMS/slug/商品、类别 502→retry 200、B 真实空店、C 停业 404、1440/390、导航购物车、无溢出及无非预期 runtime/console 错误；证据 `/tmp/map-t07-shop-real-browser-final-v17/`。
- T10 发布指针/release 同快照读取、断指针 503、no-store/revision 响应与并发旧/新版一致性已通过随机 PG 和真实浏览器验收。
- T10 预览 token 绑定、冻结快照、撤销/过期、跨商家、只读和同渲染器闭环通过随机 PG 与真实 Playwright 14 项。
- T10 publish/schedule 前置 Schema、资源、跨租户绑定和市场配置门禁完成，失败无 release/schedule/成功审计/指针副作用，随机 PG 与真实服务通过。
- T13 多包裹履约详情按真实 shipment 独立展示状态、承运商、商品数量、追踪号、事件时间地点及异常原因，不从订单总状态推测；跨买家访问返回 404，1440/390 真实 Chrome 通过，证据 `/private/tmp/map-order-fulfillment-1789122258238/evidence.json`。
- T16 买家内容橱窗仅公开已发布内容，并按目的地实时解析精确 SKU 的当前价格、库存和可售性；下架、缺货、SKU 失效或不可配送不泄漏旧交易字段，两商家同 slug 隔离。后端 5 项与真实 Chrome 22/22 通过，证据 `/private/tmp/map-t16-buyer-content/evidence-final.json`。
- T03 内置 imagegen 新生成 `global-marketplace-v2`，已接入首页和 ERP 桌面装修素材库并生成三档 AVIF；资产/素材契约各 1/1、1440/390 Chrome 14/14 通过。后端未启动，因此本证据只覆盖资源与视觉布局，不计业务 API 联调。
- T17 Shopfront/ERP Vite 配置已迁移到 ESM `import.meta.dirname`，两端经 Vite 8 原生配置加载器实际启动且原警告消失；完整构建仍留在统一门禁中验证。
- T15 经营指标 ERP 自包含真实验收已完成：Platform/Order/ERP API 与 ERP 前端由 runner 启动，Chrome 11/11、随机 PG 1/1，通过市场/商家/时间窗口、分币种 GMV/退款/净额、隔离和重复/失败回执边界，证据 `/tmp/map-t15-transaction-facts/evidence.json`。`promo_rules_api.py` 缺失 `Query` 的正式修复仍由活动编排线收口。
- 统一前端 unit 门禁已在当前共享工作树通过 42/42，报告 `/tmp/map-shop-luna-unit-v4-20260911.json`；React `act(...)` 与 SSR `useLayoutEffect` 测试环境提示保留，typecheck/build 和真实服务旅程另行计证。
- T08 草稿可靠性状态测试接入后，完整统一前端门禁已通过 47/47（43 unit + 双端 typecheck + 双端 build），报告 `/tmp/map-shop-luna-full-47-20260911.json`；真实服务 Playwright 仍按各任务证据单独计算。
- T06 完整买家纵切新增专属自包含 runner：在既有详情/Offer 基线之上补首页、搜索、类目、PDP、规格选择、精确 SKU 购物车、长标题、缺图、空目录、报价失败、失效 SKU、两商家和 1440/390 无溢出；结果见 `docs/shop-development-batch-13-20260911.md` 及 runner evidence。

## T15 活动编排纵切（2026-09-11，避开 Feynman 经营指标页面）

### 实现边界

- 不修改经营指标 ERP 页面；新增独立的 ERP 桌面“店铺活动编排”入口。
- 复用 `shop_promo_rules` 作为金额求值权威，通过活动 payload 绑定 Catalog 真实集合成员、市场国家、起止时间、登录/会员资格，并新增 `version` 乐观并发字段。
- Catalog 新增内部集合成员查询，ERP 创建/更新活动前必须验证当前租户集合存在且有在售商品；不存在或空集合 fail-closed。
- Shopfront 新增公开活动读取，只返回服务端确认的当前活动；公开页和结账求值都再次过滤时间、市场、真实商品成员与资格，不能由浏览器制造优惠。
- 活动更新使用 `expected_version`；旧编辑器提交明确返回 `409 promo_activity_version_conflict`，不得覆盖新活动。
- ERP 是桌面网页产品；Shopfront 覆盖 1440px 与 390px 买家浏览。全链路不 mock、不 `route.fulfill`、不部署、不真实扣款。

### 修改文件

- `MAPstore/backend/domain/commerce_order_models.py`
- `backend/alembic/versions/20260911_0202_shop_promo_activity_version.py`
- `backend/app/infra/service_client.py`
- `MAPstore/services/shop_catalog/internal_api.py`
- `MAPstore/services/shop_catalog/storefront_api.py`
- `MAPstore/services/shop_order/promo_engine.py`
- `MAPstore/services/shop_order/api.py`
- `MAPstore/services/shop_order/internal_api.py`
- `MAPstore/services/shop_erp/promo_rules_api.py`
- `MAPstore/webfront/apps/shopfront/src/api/client.ts`
- `MAPstore/webfront/apps/shopfront/src/api/hooks.ts`
- `MAPstore/webfront/apps/shopfront/src/storefront/content.tsx`
- `MAPstore/webfront/apps/erp/src/api.ts`
- `MAPstore/webfront/apps/erp/src/pages/MarketingPage.tsx`
- `MAPstore/webfront/apps/erp/src/storefront/StorefrontActivitiesPanel.tsx`
- `backend/tests/t15_storefront_activity_local_harness.py`
- `backend/tests/t15_storefront_activity_playwright.mjs`
- `backend/tests/t15_storefront_activity_runner.mjs`
- `backend/tests/test_storefront_activity.py`

### 专属 Codex 提示词

- 后端：`检查 T15 活动是否绑定当前租户 Catalog 真实集合、市场、起止时间与实际资格；Order 求值必须与 Shopfront 展示使用同一 fail-closed 规则，过期/未开始/无资格/无集合成员不得产生优惠；活动编辑使用 expected_version，冲突返回 409，不得改支付 provider。`
- Shopfront：`只消费真实 /v1/shop/storefront/activities 与真实集合商品接口；活动失败、市场不符、资格不足或时间窗口外不显示优惠；不要用 mock、route.fulfill、本地推断金额；保持桌面 1440 与买家移动 390 可用。`
- ERP：`仅在桌面 ERP 增加店铺活动编排面板，不进入经营指标页面；创建/更新活动必须提交真实 collection handle、市场、时间和资格，显示服务端返回的版本；409 版本冲突要显式提示并停止覆盖。`
- 验收：`启动 t15_storefront_activity_runner.mjs，使用 bundled Playwright 的 chromium.launch({channel:'chrome'})，等待真实服务 health 后覆盖 Shopfront 1440/390、ERP 桌面、租户隔离、时间/市场/资格过滤与 stale version 409；保留截图和 evidence.json，不 mock、不扣款、不部署。`

### 验收记录

- 命令：`node backend/tests/t15_storefront_activity_runner.mjs`
- 证据目录：runner 执行后输出的 `T15_EVIDENCE_DIR`，包含 Shopfront 1440/390、ERP 1440 截图与 `evidence.json`。
- 本切片不触碰 Feynman 负责的经营指标页面。

## T06 完整真实纵切复验结果（2026-09-11）

- 结果：通过。专属真实 runner 启动隔离 Catalog/Shopfront/Order 服务（gateway `8827`、Shopfront `5827`），系统 Chrome 在 1440px/390px 执行，共 38 项断言通过。
- 覆盖：首页与真实 marketplace API、精确 SKU 搜索、服务端类目过滤、商品详情、长标题、缺图、规格选择、精确 SKU 加购、真实购物车 seller/product/variant 持久化、DE 报价失败、失效 SKU fail-closed、空类目、两商家隔离和横向溢出。
- 实际修复：买家 `CategoryPage` 从单店 `/v1/shop/products` 改为跨商家 `/v1/shop/marketplace/products`，保留 Catalog 服务端类目硬条件；专属 Playwright 同步修正真实 `/store` basename、主操作定位、`Your cart` 无障碍名称和预期报价 422 控制台记录。
- 证据：`/tmp/map-t06-complete-vertical-1789124537937/evidence.json`。此前失败 evidence 保留，未使用 mock/`route.fulfill`，未扣款、未部署、未 git。

## T15 最终验收补充（2026-09-11）

- 正式代码修复 `promo_rules_api.py` 的 `from fastapi import ..., Query` 导入，并纳入模块导入及 T15 聚焦测试；不以 runner monkeypatch 作为完成依据。
- 修正真实活动集合查询的导入、Shopfront `/store` 基址、正式 ERP promo-rules 路由和真实 ERP 登录选择器；fixture 使用正式 `grid` 字段契约。
- 真实验收：`node backend/tests/t15_storefront_activity_runner.mjs`，隔离 API 8201、Shopfront 5201、ERP 5202 自动启动并清理。通过 Shopfront 1440/390、CA→US 市场过滤恢复、活动时间窗口、集合/租户隔离、ERP 桌面活动编排、版本冲突 409、runtime/console 门禁。未触及 Feynman 经营指标页面，无 mock、`route.fulfill`、部署或真实扣款；证据由 runner 写入 `T15_EVIDENCE_DIR/evidence.json` 及截图。

## T11 同款商品归并治理纵切（2026-09-11）

### 实现边界

- 先复用现有 MarketplaceProduct、MarketplaceOffer 和 Offer 审批历史；新增独立 `MarketplaceIdentityLinkAudit`，不复制既有 Offer 审批记录。
- 仅接受 GTIN、品牌 + MPN 或平台人工绑定证据；证据与当前真实商品/变体事实不匹配时拒绝，标题相似不能自动归并。
- 每条关联保留精确 `product_id`/`variant_id`，Shopfront comparable offers 只在同一可审计依据签名内比较，防止把不同 SKU/变体混为同款；卖家租户始终隔离。
- 归并/解除仅平台 curator 可操作，必须填写原因、操作者、前后快照和 `expected_version`；旧版本返回 409，审计表由数据库触发器禁止修改/删除。
- ERP 入口位于商品中心的「同款归并治理」，只做桌面网页；没有新增手机版 ERP。

### 修改文件

- `MAPstore/backend/domain/catalog_models.py`
- `backend/app/infra/db_bindings.py`
- `backend/alembic/versions/20260911_0203_marketplace_identity_link_governance.py`
- `MAPstore/services/shop_catalog/offers_api.py`
- `MAPstore/webfront/apps/erp/src/api.ts`
- `MAPstore/webfront/apps/erp/src/components/IdentityLinkGovernancePanel.tsx`
- `MAPstore/webfront/apps/erp/src/pages/StockPage.tsx`
- `MAPstore/webfront/apps/erp/src/navigation.tsx`
- `backend/tests/test_marketplace_identity_links.py`
- `backend/tests/test_marketplace_identity_links_pg.py`
- `backend/tests/identity_link_governance_playwright.mjs`
- `backend/tests/identity_link_governance_runner.mjs`

### 专属 Codex 提示词

- 后端：`核对 MarketplaceProduct/MarketplaceOffer 现有模型，只补同款归并缺口；同款依据必须是 GTIN、品牌+MPN 或平台人工绑定，并和真实精确变体事实匹配，禁止按标题自动合并；保留 product_id/variant_id、商家租户隔离、权限、原因、操作者、前后快照与 expected_version 并发冲突；不要复制既有 Offer 审批历史。`
- ERP：`仅在平台 ERP 桌面商品工作区增加同款归并治理；展示卖家租户、精确商品/SKU/变体、当前主档、证据和版本；归并/解除调用真实 API，409 不覆盖新版本，不能添加手机版 ERP。`
- Shopfront：`只消费真实 comparable offers 接口；按精确 product_id/variant_id 和可审计证据签名过滤，不能从标题或主档推断不同 SKU 同款，也不能跨商家租户泄漏。`
- 验收：`使用隔离真实服务和 PostgreSQL，Playwright 从 /Users/feifei/.cache/codex-runtimes/codex-primary-runtime/dependencies/node/node_modules/playwright/index.mjs 导入并 chromium.launch({channel:'chrome'})；覆盖平台 ERP 1440、ERP 390 桌面边界、真实归并/解除、版本冲突、权限、历史和 Shopfront 精确 SKU comparable offers；不 mock、不 route.fulfill、不扣款。`

### 验收记录

- `./.venv-test/bin/python -m pytest backend/tests/test_marketplace_identity_links.py -q --disable-warnings`：`2 passed`。
- `COMMERCE_RECEIPT_TEST_URL=postgresql+asyncpg://map_test@127.0.0.1:55439/postgres PYTHONPATH=backend:. ./.venv-test/bin/python -m pytest backend/tests/test_marketplace_identity_links_pg.py -q -o addopts='' --disable-warnings`：`1 passed`，覆盖真实迁移、并发版本、RLS 与 immutable audit。
- `node backend/tests/identity_link_governance_runner.mjs`：自启动 8898 API、5898 Shopfront、5899 ERP 并清理；真实 Chrome `11/11` 通过。最终证据 `/private/tmp/map-t11-identity-links-1789126447608/evidence.json`，截图同目录 `erp-1440-before.png`、`erp-1440-merged.png`、`erp-390-boundary.png`。
- 首轮 8897 监听权限、旧代理端口、错误路由/选择器等失败日志均保留在此前 `/private/tmp/map-t11-identity-links-*` 目录；最终 runner 未出现 Chrome SIGABRT。全程未部署、未提交 git。

## T17 迁移链 0203/0203b/0204 修复与门禁结果（2026-09-11）

- 保留 marketplace identity governance 的已部署 revision `0203`；将未部署的 order content attribution revision 改为 `0203b`，同步文件名、专项扫描测试和文档引用，迁移 schema/业务 SQL 保持不变。
- 新增 `0204` merge-only revision，唯一 `alembic heads` 为 `0204`，其双父为 `0203`、`0203b`，自身无 schema 操作。
- `0192` 采用条件检查实现向前兼容：空库和已有旧状态均不会重复加列；不重写历史 revision 语义。
- 真实命令：`T17_MIGRATION_DATABASE_URL='postgresql+psycopg2://map_test@127.0.0.1:55439/postgres' PYTHONPATH=backend:. ./.venv-test/bin/python backend/scripts/t17_migration_release_gate.py --output /private/tmp/map-t17-migration-release-20260911`。结果通过，包含 fresh base→0204、两分支表/约束/触发器检查、旧 0191→head、`0203b→0202`、`0201→0199`、head 降级 fail-closed、custom dump/restore 和恢复后复验。
- 证据：`/private/tmp/map-t17-migration-release-20260911/release-manifest.json`。随机 `t17_*` schema 已清理；未部署、未删除真实环境数据、未完成生产备份。

## T16 内容导购到真实订单归因与 consent 故障恢复（2026-09-11）

### 实现边界

- 复用真实 journal 精确 SKU 橱窗、买家明确分析同意和 T15 服务端交易事实；不把客户端金额、支付状态或退款声明当作事实。
- Shopfront 覆盖 1440/390 买家浏览；ERP 是桌面网页，只验收桌面经营展示，不添加手机版 ERP。
- 仅使用隔离真实 Catalog/Order/ERP API 和真实数据；无 `route.fulfill`、业务 mock、扣款、部署或 git。consent 请求故障只用于验证真实 fail-closed UI。

### 已完成

- 服务端 HMAC 来源能力绑定内容租户、商家租户、商品和精确变体；跨商家、同 slug、错 SKU、篡改 token 不归因。
- 来源从 journal 点击贯穿 PDP、真实购物车和 checkout；Order 仅在当前 consent receipt、会话和精确 SKU 事件合法时保存来源快照。
- `payment_success` 仅由 paid Order/provider reference 产生，稳定幂等；失败支付不写成功事实，重复确认不放大，退款不改变 GMV/退款/净额分开口径。
- consent GET/POST 失败时 analytics 保持 off；“继续且不采集”只写本地 dismiss，不创建服务器 consent、不补发历史事件；恢复后偏好入口可重新明确同意，撤回继续停止后续采集。
- 修复跨页面 transient `unknown/error` 清除 analytics session 的问题：保持 fail-closed，同时保留会话供恢复后的明确同意链路使用；明确 denied 仍清理会话。

### 专属 Codex 提示词

- 后端：`核对 journal、Catalog、Order 和 T15 交易事实，只补 T16 内容来源到真实订单的缺口。来源能力必须绑定内容租户、商家租户、product_id、variant_id，由服务端验证后写来源快照；原始 token、客户端金额、支付状态不得作为事实落库；失败支付、退款和重复 provider 回执按真实事实与稳定幂等键处理，不得跨商家归因。`
- Shopfront：`复用真实 journal、PDP、购物车、checkout 和 consent store，保持 1440/390。GET/POST consent 失败必须 analytics off/fail-closed，但买家必须能明确选择继续且不采集并关闭遮罩；本地 dismiss 不得伪装服务器 consent、不补采历史，恢复后保留重新明确同意与撤回入口。来源 token 只作不透明能力传输，不在前端推断成交。`
- ERP：`仅在桌面 ERP 展示服务端确认的内容归因订单事实，按商家和内容来源隔离；不增加手机版 ERP，不读取客户端金额或支付状态，不用平台总量替代商家归因。`
- 验收：`启动 t16-content-order-attribution.runner.mjs，自包含启动隔离 Catalog/Order/ERP API、Shopfront 和 ERP，等待 health 后用绝对 Playwright runtime 与 chromium.launch({channel:'chrome'})。覆盖真实 consent 故障→继续购物→恢复→明确同意→撤回、两商家同 slug、精确 SKU、add_to_cart、begin_checkout、失败支付、重复确认、退款/GMV/净额及 ERP 桌面；禁止 route.fulfill/mock/扣款/部署，输出 evidence.json。`

### 验收记录

- `backend/tests/test_t16_content_order_attribution.py`：`2 passed`。
- `node MAPstore/webfront/apps/shopfront/acceptance/t16-content-order-attribution.runner.mjs`：隔离 gateway `8837`、Order `8838`、Shopfront `5837`、ERP `5838` 自动启动并清理，真实验收通过。
- 最终证据：`/tmp/map-t16-content-order-1789126668205/evidence.json`。本地隔离证据不代表生产部署。

## T02 全关键旅程可访问性补充（2026-09-11）

### 实现边界

- Shopfront 覆盖首页、搜索/列表、PDP、店铺、购物车、checkout、订单和售后边界的 1440/390；ERP 只验收装修器、活动、售后桌面 1440，不增加手机版 ERP。
- 只使用隔离真实服务、真实 API 数据和系统 Chrome Playwright；不使用 axe 结果替代交互，不使用 `route.fulfill`/业务 mock，不部署、不提交。

### 已落地修复

- checkout 的分析偏好与客服入口在 checkout 路由进入正常文档流安全栏，避免固定浮层覆盖地址输入、错误文案和当前焦点；入口仍可键盘访问，客服 modal 保留关闭后的触发器焦点恢复。
- 搜索/列表筛选 checkbox 标签、PDP 规格按钮、购物车数量按钮和目的地选择器补齐 44px 触控区域。
- 新增 `t02-key-journeys-a11y.playwright.mjs` 与 `t02-key-journeys-a11y.runner.mjs`，记录页面语义、焦点、dialog、表单、RTL、reduced-motion、滚动遮挡和 ERP 桌面证据。

### 验收事实

- 最新命令：`node MAPstore/webfront/apps/shopfront/acceptance/t02-key-journeys-a11y.runner.mjs`。
- 本轮补齐 buyer Shopfront PDP 数量步进器、规格选项、报价分页和商家分页的 44px 盒模型，让真实商品点击等待 URL/详情 API，并为未登录订单空态补充实际 `h1`；随后将 runner 的导航 ready 策略一次性统一到所有路由：真实 URL、`networkidle`/真实 loading 状态、唯一 `h1` 或明确空错态稳定后再做标题与可访问性断言。
- 最新一次完整真实证据 `/tmp/map-t02-key-journeys-a11y-1789131778653/evidence.json`：Shopfront 1440、Shopfront 390、ERP 1440 均实际执行，`102` 项中 `89` 通过、`13` 失败；失败时记录 URL、title、heading 与截图，单个路由失败不会跳过后续视口。剩余失败为首页 URL ready 超时、搜索/列表/商家分页 `40x44`、PDP 标题、checkout 的非法 `:visible` 选择器，以及 ERP 登录未完成造成的后续桌面页面连带失败。
- 两次历史失败证据继续保留：`/tmp/map-t02-key-journeys-a11y-1789127662374/evidence.json`、`/tmp/map-t02-key-journeys-a11y-1789131085870/evidence.json`。当前不宣称 T02 通过；不 mock、不 `route.fulfill`、不部署、不提交；ERP 边界保持桌面网页，Shopfront 覆盖桌面与买家移动宽度。
## T10 发布历史与恢复 UI 纵切（2026-09-11）
- 复用既有 release、pointer、preview 和 publish gate 后，确认后端已有 `list_releases`、`release_diff`、`restore_release` 与买家快照读取能力，本次未重复实现发布业务语义。
- ERP 1440px 真实 Chrome 已覆盖：发布历史、当前线上 revision 与目标 revision 比较、恢复旧版本生成新 revision，以及并发 409 恢复提示和可恢复重试。
- 恢复失败边界已覆盖：stale restore 返回 409 时，发布指针、release 数量和成功恢复审计均不变化；只有重试在最新线上 revision 上执行才生成新 revision。
- Shopfront 1440px/390px 真实 Chrome 已确认恢复后立即读取完整旧快照，包含正文与精确商品绑定，不显示新版本内容。
- 新增前端恢复冲突错误封装、比较基线显示和 ERP 恢复冲突操作；新增 PostgreSQL stale restore 无副作用测试及自包含 Playwright 验收脚本。
- PostgreSQL 命令结果：`2 passed`；Playwright 命令结果：9 项通过，`routeFulfillUsed: false`，无未预期浏览器错误。
- Playwright 证据：`/private/tmp/map-t10-release-history-20260911/evidence.json`、`erp-1440-history-diff.png`、`shopfront-390-restored.png`、`process-logs.json`。
- 本项未部署、未提交 Git；ERP 仅桌面验收，Shopfront 覆盖桌面与移动宽度。
### T05 module protocol consistency follow-up (2026-09-11)

Added `docs/storefront-module-support-matrix.json` as the machine-checked authority across the ERP registry/editor, backend schema and publish gate, and Shopfront renderer. The canonical editable set is hero/grid/collection/rich_text schema v1; compatibility aliases remain renderer-only. Unknown and higher-version payloads preserve ERP data, reject publication, and fail closed in Shopfront. Registry/security contracts, both typechecks, and real Chrome Playwright 6/6 (ERP 1440; Shopfront 1440/390; no overflow/pageerror/console error) are recorded in `MAPstore/webfront/apps/erp/src/storefront/T05-MODULE-PROTOCOL-STAGE-REPORT-20260911.md`.
## T12 税费/到岸费用一致性最终纵切（2026-09-11）
- 在既有 shipping quote、目的地上下文和税规计算基础上，补充服务端 `quote_id` 与逐项费用事实：item/shipping/tax/duty/brokerage 都有状态、来源和币种；brokerage 没有真实 provider 结果时保持 `not_quoted/null`。
- 未配置税规不再通过 `0` 表示已确认税费；商品页、购物车、结账和订单详情只渲染 confirmed 金额，未知项明确说明，不显示免费/已含税假象。
- Checkout 将当前 quote_id 传给 Order；Order 在库存预占、支付和订单写入前重算同店同 SKU 集合，过期目的地、数量、币种或 quote 返回 409，失败不进入支付副作用。
- 新增真实两商家两市场隔离 harness：merchant A/B 均配置 US DDP、CA DDU，DE 无配送；真实 Playwright 覆盖商品页→购物车→结账、数量/目的地重算、失败清除旧 quote、币种标识和 brokerage 未报价提示，Shopfront 1440/390。
- 后端回归结果：税费专项 `14 passed, 1 skipped`；随机 PostgreSQL `1 passed`。真实 Playwright 结果：12 checks、6 quote requests、`routeFulfillUsed:false`。
- 文件：`backend/tests/t12_landed_cost_local_harness.py`、`backend/tests/t12_landed_cost_real_playwright.mjs`、`backend/tests/test_t12_landed_cost_consistency_postgres.py`；证据：`/private/tmp/map-t12-landed-cost-20260911/evidence.json`。
- 未新增业务表、未mock、未`route.fulfill`、未扣款、未部署、未提交 Git；真实物流/税务 provider 生产验证仍未宣称完成。
