# 二期 ERP/Admin 前端全能力对齐实施计划

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 让 ERP、平台 Admin 和 Agent 工作台覆盖二期 A-F 已落地的后端能力，并以统一的信息架构、状态反馈、权限显示和配置体验替代旧的分散页面。

**Architecture:** 不重写现有 React 应用，而是保留现有页面和共享组件，先建立统一 API/route registry，再按“商家经营、平台治理、Agent 引擎”三条工作流补页面。ERP 负责租户经营与 E/D 配置，Admin 负责平台级治理、计费、通道和运维，Agent 工作台负责 F 的 runs、eval、playbook、RSI proposal 和安全门禁。所有页面只通过 typed API client 访问后端，不在组件内拼接裸请求。

**Tech Stack:** React 18, TypeScript, React Router, React Query, `@map/shared`, Tailwind CSS, Vite.

---

## 0. 当前差距

- ERP `App.tsx` 只注册主导航和少数聚合页，已有的 `ProductsPage`、`FulfillmentPage`、`MigrationPage`、`WebsitePage` 等页面无法全部直达。
- Console `App.tsx` 只注册约 10 个页面，风险、Workflow、MCP、Sandbox、Commerce 等页面存在但没有统一入口或状态导航。
- ERP `api.ts` 已有 A-C 大量接口，但 D/E 的 order operations、warehouse routing、inventory integrity、merchant API、APAC setup、data transfer 等接口没有完整 typed client。
- F 的 Loop/Graph/Harness/RSI 页面没有统一的引擎概览、Eval Gate、proposal review 和 rollout 视图。
- 页面普遍缺少 loading/error/empty/success 统一反馈，配置类表单缺少 preview、dry-run、幂等 request id 和危险操作确认。

## 1. 交付分层

### Phase 1：前端基座和能力矩阵

- 建立 `webfront/packages/shared/src/api/` 的通用 request、错误、分页、mutation 状态约定。
- 建立 `webfront/apps/erp/src/navigation.tsx` 与 `webfront/apps/console/src/navigation.tsx`，每个后端能力注册 `route`、`label`、`permission`、`api methods` 和 `status`。
- 为所有页面统一 `PageHeader`、`FilterBar`、`DataTable`、`DrawerForm`、`ConfirmDialog`、`AsyncState`、`JsonPreview`、`AuditTimeline`。
- 所有写操作统一显示 pending、成功、服务端错误、权限错误和 request id。

### Phase 2：ERP 商家经营面

- 订单与履约：订单详情、拆单/合单、改址、改品、补发、分仓路由、Shipment/ShipmentItem、库存锁定。
- 商品与库存：商品模型属性、捆绑、关系、搜索同义词、库存批次/效期、预售、缺货登记。
- 客户与渠道：客户分层、积分、储值、订阅、通知偏好、通知 provider、B2B 价格阶梯和报价审批。
- 亚太配置：一个 `APAC Setup` 向导消费 `GET /v1/erp/apac/setup/schema` 和 `POST /v1/erp/apac/setup`，支持 preview/apply、request id、按 section 显示结果和错误。
- 平台集成：商户 API Key、scope、掩码、Webhook 订阅、投递记录和死信重投。
- 站点与迁移：多店铺、多站点绑定，Shopify/Amazon 导入预览、执行、错误报告和全量导出。

### Phase 3：平台 Admin 治理面

- 商户和用户：租户、用户、平台管理员、细粒度角色、agent service account。
- 资金和通道：支付通道、密钥掩码、SecretBox 状态、结算、提现、税务和账单。
- 运行治理：服务器健康、日志、pipeline heartbeat、Kafka/Flink、风险规则、sandbox、MCP、Workflow runs。
- API/Webhook 治理：租户业务 API 使用量、scope、Webhook 失败/死信和重投。
- 配置安全：所有高风险写操作显示影响范围、dry-run 结果、审计 actor_kind 和回滚提示。

### Phase 4：F Agent 工作台

- Engine overview：Loop/Graph/Harness/RSI 当前版本、健康、边界和连接状态。
- Eval：Eval suites、cases、visible/held-out 分离、score、variance、gate result。
- Runs：Agent run、tool calls、blocked calls、context trimming、structured evidence、replay。
- Playbooks：版本 diff、候选变更、审批、shadow/canary/full rollout 和一键回滚。
- RSI：outcome summary、proposal、L-X 拦截理由、human review、apply result 和限速状态。
- Domain packs：commerce cart-recovery/pricing 运行面板，SEO domain 接入状态和第二域零引擎改动证据。

## 2. API 对齐规则

- 每新增一个页面，必须先在对应 `api.ts` 增加 typed method，再写组件。
- API method 命名使用资源动作：`listX`、`getX`、`createX`、`updateX`、`deleteX`、`previewX`、`applyX`、`retryX`。
- 所有列表接口统一 `{items|orders|... , total, page, page_size}` 适配层，组件不直接解析后端信封。
- 所有危险 mutation 统一接受 `request_id` 或由 client 自动生成，并将服务端错误原文展示在表单附近。
- 权限由后端最终裁决；前端根据 session role/scope 隐藏入口，但不能把隐藏当作安全措施。
- 密钥字段只显示一次性明文输入和掩码结果，列表、详情、错误、审计摘要均不得显示明文。

## 3. 任务拆分

### Task 1：建立前端能力矩阵和共享状态组件

**Files:**
- Create: `webfront/apps/erp/src/navigation.tsx`
- Create: `webfront/apps/console/src/navigation.tsx`
- Modify: `webfront/packages/shared/src/`
- Modify: `webfront/apps/erp/src/components/`
- Modify: `webfront/apps/console/src/components/`
- Test: `webfront/apps/*/src/` typecheck/build

- [x] 将现有页面、后端路由和权限 scope 建成两份 navigation registry。（2026-08-17 验证：`webfront/apps/erp/src/navigation.tsx`、`webfront/apps/console/src/navigation.tsx` 均存在，`route-smoke.ts` 校验 route/permission/apiMethods 三要素齐全；今天修复后 erp=18、console=22 条目全部通过）
- [ ] 将所有页面的 loading/error/empty/success 状态统一到共享组件。差：`webfront/packages/shared/src/ui.tsx` 只有 `Button/StatusBadge/Card/Spinner/EmptyState` 5 个组件；ERP 另建了一套本地库 `apps/erp/src/components/ui.tsx`（`Loading/Empty/ErrorBox/Table/Modal/Pagination` 等），Console 没有对应本地库、两端不共享；ERP 仅 12/37 个页面用了这些状态组件，未覆盖全部页面。
- [ ] 为表单 mutation 增加 request id、错误详情和重复提交保护。差：全仓搜索 `request_id`/`requestId` 只在 `ApacSetupPage.tsx` 一处出现，且是硬编码字符串 `"apac-setup-1"`（非按请求自动生成），不是通用的 mutation 层能力，其余页面的写操作没有 request id。
- [x] 运行 `npm run typecheck` 和 `npm run build`。（2026-08-17 实测：`npm run typecheck` 在 shared/client/console/erp/shopfront 5 个 workspace 全部通过；`npm run build:erp`、`build:console`、`build:shopfront` 均构建成功，产物写入 `backend/app/static/{erp,admin,store}`）

### Task 2：ERP 路由和旧页面收口

**Files:**
- Modify: `webfront/apps/erp/src/App.tsx`
- Modify: `webfront/apps/erp/src/components/Layout.tsx`
- Modify: `webfront/apps/erp/src/pages/*.tsx`

- [x] 将现有孤立页面全部挂入 route registry，避免同一资源存在不可达页面和重复入口。（2026-08-17 修复：审计发现 ERP 有 8 个页面 `OrderOperationsPage/WarehouseRoutingPage/InventoryIntegrityPage/DataTransferPage/NotificationsPage/MemberPage/B2bPage/ApacPaymentsPage` 在 `App.tsx` 有路由但 `navigation.tsx`/侧栏/站内均无入口链接，只能靠手输 URL 到达——已全部补进 `ERP_NAVIGATION`。Console 侧发现两处路由漂移：`navigation.tsx` 写的是 `/payment-channels`、`/workflows`，`App.tsx` 实际路由是 `/payments`、`/workflow-governance`，导致点击侧栏「Payment Channels/Workflows」会命中 `*` 通配路由被弹回首页——已改正；另有 `ApiKeysPage/OpsPage/ConfigPage/MembersPage` 及 6 个 `CommerceXxxPage` 共 10 个孤儿页面同样补齐导航项。修复后 `route-smoke` 由 erp=10/console=12 增至 erp=18/console=22，`npm run typecheck` 与 `build:erp`/`build:console` 均验证通过，新导航项已出现在重新构建的 bundle 中）
- [ ] 导航分为 Dashboard、Products、Inventory、Orders、Fulfillment、Customers、Channels、Website、Finance、Agent。差：实际 IA 是合并式的 `Sourcing & Purchase / Products & Inventory / Logistics & Fulfillment / Customers & Support / Store & Channels`（Website、Finance/Settlement 作为 `Store & Channels` 内的 tab），未采用本条列出的字面分类命名；覆盖的后端能力等价，但分类结构不同，是否需要改名对齐计划文案待产品确认。
- [ ] 统一页面标题、面包屑、筛选条件 URL 化、分页和刷新行为。差：面包屑只有 `WebsitePage.tsx` 一处用了 breadcrumb，未统一；筛选条件 URL 化（`useSearchParams`）只在 ERP 7 个页面 + Console 1 个页面用到，非全站统一模式。
- [ ] 为高风险动作增加确认弹窗和服务端错误回显。差：`window.confirm` 只出现在 ERP 5 个页面（AfterSale/WorkflowEditor/Coupons/Products/ShopOrders）和 Console 2 个页面（PaymentChannels/WorkflowEditor），例如 `MerchantApiPage`（撤销 API Key/Webhook）没有确认弹窗，覆盖不全。

### Task 3：ERP D/E 页面和一键配置

**Files:**
- Modify: `webfront/apps/erp/src/api.ts`
- Create: `webfront/apps/erp/src/pages/OrderOperationsPage.tsx`
- Create: `webfront/apps/erp/src/pages/WarehouseRoutingPage.tsx`
- Create: `webfront/apps/erp/src/pages/InventoryIntegrityPage.tsx`
- Create: `webfront/apps/erp/src/pages/MerchantApiPage.tsx`
- Create: `webfront/apps/erp/src/pages/ApacSetupPage.tsx`
- Create: `webfront/apps/erp/src/pages/DataTransferPage.tsx`
- Modify: `webfront/apps/erp/src/pages/StorePage.tsx`

- [x] 增加 D API methods：订单操作、仓库路由、库存完整性、merchant API key、Webhook、数据导入导出和 site binding。（2026-08-17 验证：`apps/erp/src/api.ts` 提供 `splitOrder/reshipOrder/changeOrderAddress`、`apacCarrierRoutes/saveApacCarrierRoute`、`inventorySellable/allocateLot/registerBackorder/setPresaleWindow`、`merchantApiKeys/webhookSubscriptions`、`importData/exportData/bindSite`，对应页面调用且 `tsc --noEmit` 全部类型检查通过）
- [x] 增加 E API methods：setup schema/preview/apply、notifications、customer/loyalty、B2B、APAC payment/tax/carrier。（同上验证方式：`apacSetupSchema/apacSetup`、`notificationPreference/notificationProvider/enqueueNotification`、`adjustCustomerPoints/adjustStoreCredit/createCustomerSubscription`、`saveB2bPriceTier/createB2bQuote`、`apacPaymentMethods/saveApacPaymentMethod` 均存在且类型检查通过）
- [ ] `ApacSetupPage` 先读取 schema 生成分组表单，支持 preview → review → apply，不把字段定义硬编码在页面中。差：实际是"读 schema 只显示 version/分组数/密钥字段名等元信息"+一个原始 JSON `<textarea>` 让用户直接编辑整份配置，并不是按 schema 动态生成的分组表单控件；preview/apply 两个按钮和 mode 参数是有的，但不是计划描述的表单体验。
- [ ] 将每个 apply section 的 counts/errors/audit request id 以结果卡展示，失败 section 可单独重试。差：`ApacSetupPage` 结果区只有一张整体卡片（ok/error + 原始 JSON dump），没有按 section 拆分的结果卡，也没有单独重试入口；`request_id` 取自 `DEFAULT_CONFIG` 的硬编码字符串，不是自动生成。
- [ ] 为密钥、税率、支付方式、Webhook 增加敏感字段遮罩和危险操作确认。差：`MerchantApiPage` 有 `secret_masked` 掩码展示，但撤销/轮换等操作未见 `window.confirm` 或确认弹窗；`ApacPaymentsPage` 未见掩码或确认逻辑。

### Task 4：Console 全平台治理对齐

**Files:**
- Modify: `webfront/apps/console/src/App.tsx`
- Modify: `webfront/apps/console/src/components/Layout.tsx`
- Modify: `webfront/apps/console/src/api/` or existing API modules
- Modify: `webfront/apps/console/src/pages/*.tsx`

- [x] 挂载已有但不可达的 Risk、Sandbox、MCP、Workflow、Commerce、Payment、API Key 页面。（2026-08-17 验证：Risk/Sandbox/MCP 原本已在 `CONSOLE_NAVIGATION`；Payment 和 Workflow 因路由漂移实际不可达，Commerce 6 个子页面和 API Key 页面完全没有导航入口——今天已全部修复/补齐，见 Task 2 记录）
- [ ] 增加租户/用户/角色/agent service account 页面及 actor_kind 审计展示。差：租户/用户（`UsersPage`）、角色（`MembersPage`，今天补了导航入口）、`actor_kind` 审计展示（`AuditPage.tsx` 中存在）都验证到了；但全仓搜索 `service_account`/`serviceAccount` 无匹配，"agent service account" 页面未实现。
- [ ] 增加支付、结算、税务、Webhook dead-letter 和 pipeline 健康卡片。差：支付（`PaymentChannelsPage`）和 pipeline 健康（`OpsPage` 的 `pipelineStatus`）都在；但 Console 里搜不到「结算」专属页面（结算在 ERP 侧 `SettlementPage`，不在 Admin）、搜不到 `tax`、搜不到 `dead_letter`/`deadLetter` 关键字，税务和 Webhook dead-letter 卡片未实现。
- [ ] 所有平台级高风险动作展示影响租户、金额、目标对象和审计记录。差：本次收口未逐个 mutation 核对该 UX 细节，超出 typecheck/route-smoke/build/CI 收口范围，需要单独走查确认。

### Task 5：F Agent 工作台

**Files:**
- Modify: `webfront/apps/erp/src/api.ts`
- Modify: `webfront/apps/erp/src/pages/AgentPage.tsx`
- Create: `webfront/apps/erp/src/pages/agent/EngineOverviewPage.tsx`
- Create: `webfront/apps/erp/src/pages/agent/EvalPage.tsx`
- Create: `webfront/apps/erp/src/pages/agent/PlaybooksPage.tsx`
- Create: `webfront/apps/erp/src/pages/agent/RsiPage.tsx`
- Modify: `webfront/apps/console/src/pages/RunsPage.tsx`

- [ ] 增加 engine/eval/playbook/rsi API client 类型和错误适配。差：`apps/erp/src/pages/AgentPage.tsx` 目前只有 `overview/tasks/source/quick/memory` 五个 tab，全仓搜索 `playbook`（大小写不敏感）在 `apps/erp/src` 零匹配，`eval`/`held_out`/`variance`/`EvalGate` 只在 `api.ts` 和 `PurchasePage.tsx` 出现（均为无关误命中，不是 F Eval 页面）。Engine overview/Eval/Playbooks/RSI 四个子页面在计划里点名要建，但 ERP 里实际不存在，Console 的 `RunsPage.tsx` 是遗留页面（`navigation.tsx` 文件头注释明确写「F Agent 工作台暂不纳入」）。
- [ ] 展示 run/tool/blocked/context/evidence/replay 的完整证据链。差：同上，承载这个能力的页面未建成，无法核实。
- [ ] 展示 Eval Gate、held-out、variance 和 rollout 阶段，不把 sim 结果伪装成 prod 结果。差：同上，Eval 页面不存在。
- [ ] RSI proposal 默认只读；L-C 以上必须展示人审状态，apply/rollback 需要明确确认。差：同上，RSI 页面不存在。本任务 4 项均需要新的前端开发工作，超出本次「跑通已有实现 + 收口验证」的范围，留给下一波实现。

### Task 6：前端质量门禁和部署产物

**Files:**
- Modify: `webfront/package.json`
- Modify: `.github/workflows/ci.yml`
- Create: `webfront/scripts/route-smoke.ts`
- Modify: `README.md`

- [x] 增加 ERP/Admin route smoke：每个 registry route 有组件、权限、API method 和 fallback。（`webfront/scripts/route-smoke.ts` 已存在，只校验 route/permission/apiMethods 三要素非空，不校验组件/fallback 是否真实存在；2026-08-17 新增 `webfront/scripts/run-route-smoke.mjs` 运行入口 + `npm run route-smoke` 脚本，用仓库已有的 esbuild 依赖把它 bundle 成 ESM 执行——因为仓库没有 ts-node/tsx，Node 原生 TS 类型擦除又不解析无扩展名的相对导入。实测 `npm run route-smoke` 输出 `route smoke ok: erp=18 console=22`）
- [ ] 增加 API contract fixtures：E setup、D merchant API、F eval/rsi 的响应 envelope 与类型一致。差：全仓未找到对应 fixture 文件，本次未新建（不在本次「跑通+接线」范围内，需要单独的契约测试开发工作）。
- [x] CI 执行 `npm run typecheck`、ERP build、Console build、Shopfront build。（2026-08-17 新建 `.github/workflows/webfront.yml`：`webfront/**` 路径触发，跑 `npm ci` → `npm run typecheck` → `npm run route-smoke` → `build:erp` → `build:console` → `build:shopfront`，本地用相同命令实测全部通过）
- [ ] 生产部署同时更新 `app/static/erp`、`app/static/admin`、`app/static/store`，并验证 `/erp/`、`/admin/`、`/store/` 最终 bundle。差：本地已实测三个 app 的 `vite build` 全部成功产出到对应 `backend/app/static/*` 目录（`git diff --ignore-all-space` 显示与仓库现有产物字节级一致，只有 Windows CRLF/LF 差异，说明构建可复现）；但真正的「生产部署 + HTTP smoke」需要起 `backend/app/main.py` 的完整 FastAPI 实例，其 `lifespan` 会执行 `bootstrap_platform_admins/bootstrap_platform_tenant/object_storage.ensure_bucket/startup_self_check` 等强依赖 Postgres/Redis/MinIO 的启动逻辑，`python -m uvicorn app.main:app` 裸起不来；仓库现有 `.github/workflows/ci.yml` 的 `smoke` job 用 `docker compose` 起了这套基础设施但只 curl 了 `/desktop/`、`/admin/`，没有 `/erp/`、`/store/`——按本次收口指令的允许范围，这一项需要外部部署环境，本次搁置，未新增/未验证。

## 4. 完成标准

- ERP 和 Console 的 route registry 覆盖后端 A-F 已交付能力，不再存在孤立页面。
- D/E 配置具备 schema-driven preview/apply，一次操作可见分段结果和错误。
- F 页面能区分 sim/prod、visible/held-out、proposal/apply/rollback。
- 所有前端 mutation 有权限、错误、幂等和审计反馈。
- ERP/Admin/Shopfront typecheck、production build、route smoke 全部通过。
- 仅在前端静态产物构建并部署、HTTP smoke 通过后，才更新二期前端完成状态。

## 5. 收口记录（2026-08-17）

**结论：本次是「跑通已落地实现 + 修路由漂移 + 接 CI」的收口，不是补齐 Task 5（F Agent 工作台）和部分 Task 3/4 UX 细节的功能开发。上面标 `[x]` 的都是今天实际执行命令 / 读代码验证过的；标 `[ ]` 的都在行内写了具体缺口，多数需要另开的前端开发工作，不是「忘了跑」。**

**执行的命令（均在 `webfront/` 下）：**
- `npm run typecheck` — 修复前后各跑一次，5 个 workspace（shared/client/console/erp/shopfront）全部通过，零类型错误。
- `node scripts/route-smoke.ts`（用手动 esbuild bundle 验证可行）→ 正式化为 `npm run route-smoke`（新增 `webfront/scripts/run-route-smoke.mjs` 运行入口）。修复前 `route smoke ok: erp=10 console=12`，修复后 `route smoke ok: erp=18 console=22`。
- `npm run build:erp` / `npm run build:console` / `npm run build:shopfront` — 均构建成功，产物写入 `backend/app/static/{erp,admin,store}`；`git diff --ignore-all-space` 确认 shopfront 产物与仓库既有产物字节级一致（构建可复现），erp/admin 产物因导航修复而生成了新的内容哈希文件名。

**发现并修复的问题（路由漂移，视为收口范围内的失败修复）：**
1. ERP 8 个页面（`OrderOperationsPage`/`WarehouseRoutingPage`/`InventoryIntegrityPage`/`DataTransferPage`/`NotificationsPage`/`MemberPage`/`B2bPage`/`ApacPaymentsPage`）在 `App.tsx` 注册了路由，但 `navigation.tsx`、侧栏、站内任何组件都没有链接到它们——只能手输 URL 访问，已补全 `ERP_NAVIGATION`。
2. Console `navigation.tsx` 里 `/payment-channels`、`/workflows` 两条与 `App.tsx` 实际路由 `/payments`、`/workflow-governance` 不一致，点击侧栏会命中 `*` 通配路由被弹回首页——已改正为实际路由。
3. Console 另有 10 个页面同样零导航入口（`ApiKeysPage`/`OpsPage`/`ConfigPage`/`MembersPage` + 6 个 `Commerce*Page`），已补全 `CONSOLE_NAVIGATION`（顺带把 `/users` 从「Users & Members」改名「Platform Users」，避免和新增的「Team & Roles」`/members` 混淆）。

**CI 接线：** 新建 `.github/workflows/webfront.yml`，`push`/`pull_request` 按 `webfront/**` 路径过滤触发（跟随 `ci.yml` 的 concurrency/env 写法），job 顺序为 `npm ci` → `typecheck` → `route-smoke` → `build:erp` → `build:console` → `build:shopfront`；本地用相同命令逐条实测过。

**搁置项（本次收口指令允许，属外部环境依赖）：**
- HTTP smoke 验证 `/erp/`、`/admin/`、`/store/` 最终 bundle：需要起完整 FastAPI + Postgres/Redis/MinIO（`app.main` 的 `lifespan` 强依赖这些基础设施，裸 `uvicorn` 起不来），本地未起该环境，只验证了构建产物本身可复现、内容正确。
- API contract fixtures（E setup/D merchant API/F eval-rsi 响应 envelope）：未新建，需要单独的契约测试开发。
- Task 5 F Agent 工作台（Engine overview/Eval/Playbooks/RSI）：ERP `AgentPage.tsx` 目前只有 overview/tasks/source/quick/memory 五个 tab，这四块能力在前端完全不存在，需要新的功能开发，不是收口能解决的。

**未改动：** 未碰任何 `backend/*.py`、`backend/tests/`、`workbuddy/` 删除、`docs/phase3/`；本次修改仅限 `webfront/apps/{erp,console}/src/navigation.tsx`、`webfront/package.json`、新建的 `webfront/scripts/run-route-smoke.mjs`、`.github/workflows/webfront.yml`，以及构建触发的 `backend/app/static/{erp,admin,store}/*` 产物变化（未 `git add`/`git commit`，留在工作树）。
