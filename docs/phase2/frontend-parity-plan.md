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

- [ ] 将现有页面、后端路由和权限 scope 建成两份 navigation registry。
- [ ] 将所有页面的 loading/error/empty/success 状态统一到共享组件。
- [ ] 为表单 mutation 增加 request id、错误详情和重复提交保护。
- [ ] 运行 `npm run typecheck` 和 `npm run build`。

### Task 2：ERP 路由和旧页面收口

**Files:**
- Modify: `webfront/apps/erp/src/App.tsx`
- Modify: `webfront/apps/erp/src/components/Layout.tsx`
- Modify: `webfront/apps/erp/src/pages/*.tsx`

- [ ] 将现有孤立页面全部挂入 route registry，避免同一资源存在不可达页面和重复入口。
- [ ] 导航分为 Dashboard、Products、Inventory、Orders、Fulfillment、Customers、Channels、Website、Finance、Agent。
- [ ] 统一页面标题、面包屑、筛选条件 URL 化、分页和刷新行为。
- [ ] 为高风险动作增加确认弹窗和服务端错误回显。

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

- [ ] 增加 D API methods：订单操作、仓库路由、库存完整性、merchant API key、Webhook、数据导入导出和 site binding。
- [ ] 增加 E API methods：setup schema/preview/apply、notifications、customer/loyalty、B2B、APAC payment/tax/carrier。
- [ ] `ApacSetupPage` 先读取 schema 生成分组表单，支持 preview → review → apply，不把字段定义硬编码在页面中。
- [ ] 将每个 apply section 的 counts/errors/audit request id 以结果卡展示，失败 section 可单独重试。
- [ ] 为密钥、税率、支付方式、Webhook 增加敏感字段遮罩和危险操作确认。

### Task 4：Console 全平台治理对齐

**Files:**
- Modify: `webfront/apps/console/src/App.tsx`
- Modify: `webfront/apps/console/src/components/Layout.tsx`
- Modify: `webfront/apps/console/src/api/` or existing API modules
- Modify: `webfront/apps/console/src/pages/*.tsx`

- [ ] 挂载已有但不可达的 Risk、Sandbox、MCP、Workflow、Commerce、Payment、API Key 页面。
- [ ] 增加租户/用户/角色/agent service account 页面及 actor_kind 审计展示。
- [ ] 增加支付、结算、税务、Webhook dead-letter 和 pipeline 健康卡片。
- [ ] 所有平台级高风险动作展示影响租户、金额、目标对象和审计记录。

### Task 5：F Agent 工作台

**Files:**
- Modify: `webfront/apps/erp/src/api.ts`
- Modify: `webfront/apps/erp/src/pages/AgentPage.tsx`
- Create: `webfront/apps/erp/src/pages/agent/EngineOverviewPage.tsx`
- Create: `webfront/apps/erp/src/pages/agent/EvalPage.tsx`
- Create: `webfront/apps/erp/src/pages/agent/PlaybooksPage.tsx`
- Create: `webfront/apps/erp/src/pages/agent/RsiPage.tsx`
- Modify: `webfront/apps/console/src/pages/RunsPage.tsx`

- [ ] 增加 engine/eval/playbook/rsi API client 类型和错误适配。
- [ ] 展示 run/tool/blocked/context/evidence/replay 的完整证据链。
- [ ] 展示 Eval Gate、held-out、variance 和 rollout 阶段，不把 sim 结果伪装成 prod 结果。
- [ ] RSI proposal 默认只读；L-C 以上必须展示人审状态，apply/rollback 需要明确确认。

### Task 6：前端质量门禁和部署产物

**Files:**
- Modify: `webfront/package.json`
- Modify: `.github/workflows/ci.yml`
- Create: `webfront/scripts/route-smoke.ts`
- Modify: `README.md`

- [ ] 增加 ERP/Admin route smoke：每个 registry route 有组件、权限、API method 和 fallback。
- [ ] 增加 API contract fixtures：E setup、D merchant API、F eval/rsi 的响应 envelope 与类型一致。
- [ ] CI 执行 `npm run typecheck`、ERP build、Console build、Shopfront build。
- [ ] 生产部署同时更新 `app/static/erp`、`app/static/admin`、`app/static/store`，并验证 `/erp/`、`/admin/`、`/store/` 最终 bundle。

## 4. 完成标准

- ERP 和 Console 的 route registry 覆盖后端 A-F 已交付能力，不再存在孤立页面。
- D/E 配置具备 schema-driven preview/apply，一次操作可见分段结果和错误。
- F 页面能区分 sim/prod、visible/held-out、proposal/apply/rollback。
- 所有前端 mutation 有权限、错误、幂等和审计反馈。
- ERP/Admin/Shopfront typecheck、production build、route smoke 全部通过。
- 仅在前端静态产物构建并部署、HTTP smoke 通过后，才更新二期前端完成状态。
