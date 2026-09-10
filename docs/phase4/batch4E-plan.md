# Phase 4E：异常与行动闭环

日期：2026-09-02 · 状态：**PARTIAL：只读异常中心已实现；preview/execute/receipt/rollback authority 缺失**

## 审计结论

本批次复用 ERP 既有 authority，不创建第二套异常或审批表：

- `/v1/erp/ops/health` 聚合当前租户的 Outbox、履约 Saga、审批、采购跟进和物流轮询检查，并返回服务端 `generated_at`。
- `/v1/erp/events` 读取租户隔离的 `ErpOutboxEvent`，包含失败/死信、重试次数、错误、聚合对象和时间。
- `/v1/erp/agent/runs` 与 `/v1/erp/agent/runs/{id}` 读取 `ErpAgentRun`、`ErpAgentAction`、`ErpAgentApproval`；后端已有 `_erp_admin` 审批边界、幂等键和 `record_audit`。
- `/v1/erp/audit` 读取租户审计事件，后端限制 owner/admin；该页面只在管理员 Sidecar 中读取，普通角色不请求该端点，避免把 403 当成业务异常。
- `agent_tools.TOOL_SPECS` 是动作 allowlist 与 risk/approval authority；`erp_triggers` 从 tool spec 派生 `requires_approval`。本批次不复制或扩展执行 authority，UI 不维护本地 allowlist，只展示服务端返回的工具名、risk 和 requires_approval。

审计发现没有统一的异常实体、可安全通用的 rollback authority 或跨域 action proposal 写端点。因此本批次交付可验收的 read-only Exception Center + Sidecar：没有可验证 authority 时明确拒绝，不显示会产生假成功的重试/审批/回滚按钮。

### 第二纵切判定：draft → preview → confirm → execute → receipt

现有 `ErpAgentRun.plan_json`/`ErpAgentAction(status=proposed)` 只能作为服务端 draft 证据；没有独立 preview endpoint/schema。现有 `POST /agent/runs/{id}/approve` 是 owner/admin 保护的复合审批+执行端点，具备状态检查、幂等运行状态和 `ErpAuditEvent`，但不是可被 Sidecar 拆开的 confirm/execute 协议；Agent action 也没有专用 durable receipt 表/查询端点，rollback authority 不存在。故第二纵切不接入 confirm/execute/receipt，不在 UI 复制动作目录，不模拟成功；只读 Sidecar 展示这些缺口并 fail closed。

## Tests First / 验收门禁

1. ERP 新契约验证必须检查 `/exceptions` 路由、三类真实 API 来源、Sidecar、只读/拒绝文案、allowlist 与敏感字段处理。
2. 运行 `node src/lib/phase4d-verify.mjs`（保留 Phase 4D 回归）以及新增 4E 静态契约验证。
3. 运行 ERP `npm run typecheck` 与 `npm run build`；如被仓库既有错误阻塞，必须列明文件和错误，不可隐藏。
4. 后端运行与异常/Agent 相关测试（若测试依赖环境可用），至少覆盖 tenant_id 过滤、角色 403、重复幂等和审批/审计链不被 read-only 页面绕过。本次已运行并通过（6 passed），精确命令为 `./.venv-test/bin/pytest -q backend/tests/test_erp_agent.py backend/tests/test_erp_reliability.py::test_outbox_enqueue_is_idempotent`；精确节点为 `backend/tests/test_erp_agent.py::test_1688_adapter_normalizes_supplier_fields`、`backend/tests/test_erp_agent.py::test_canonical_cents_are_not_scaled_twice`、`backend/tests/test_erp_agent.py::test_agent_plan_cannot_invent_tools_or_skip_publish_approval`、`backend/tests/test_erp_agent.py::test_purchase_lifecycle_drives_agent_tracking_run`、`backend/tests/test_erp_agent.py::test_purchase_cancel_marks_tracking_run_completed`、`backend/tests/test_erp_reliability.py::test_outbox_enqueue_is_idempotent`。
5. 有真实 ERP 登录会话时浏览器验收：异常为空、健康异常、Outbox 死信、Agent 待审批、未知动作拒绝、普通角色不请求 audit、Sidecar Escape 关闭。

`phase4e-verify.mjs` 还覆盖错误自由文本的整段隐藏契约（Bearer、`sk-live-*`、URL query credential、任意供应商拼接字符串均不进入显示摘要）；错误详情只能到受控日志查看。

## 交付纵切

### Exception Center

`ExceptionCenterPage` 将三类读 API 合并为统一列表：健康检查非零项、Outbox `failed/dead` 事件、Agent `failed/awaiting_approval` 运行。严重级别按死信/失败优先，列表保留 source、status、created_at 和经安全处理的服务端证据；`error`/`last_error` 自由文本整段隐藏，不进入列表、Sidecar 或 evidence JSON。只使用 API 返回数据，加载、部分失败和真实空集合分别显示标准状态。

### Read-only Sidecar / ActionProposal

点击异常打开右侧 Sidecar：展示租户边界、来源、事实快照、Agent detail、ActionProposal、审批要求、服务端返回的风险、状态和管理员可匹配审计记录。`error`/`last_error` 自由文本整段不回显，只显示“错误详情已隐藏，请到受控日志查看”；其它输入/输出递归隐藏 secret/token/password/api key/private key 等值，只保留 `secret_ref`。UI 不复制服务端 TOOL_SPECS、不判断动作是否获授权；即使服务端返回未知工具，本页也只显示“服务端工具记录（UI 只读）”，绝不提供执行控件。服务端仍是唯一 authority。

### 路由、权限与兼容

`/exceptions` 使用 `erp.read` 作为前端入口过滤，后端三个读 API 各自继续执行服务端 auth/tenant 隔离；旧路由不改变。管理员 audit 查询只有 owner/admin 才启用；这不是前端授权升级。所有写动作继续复用已有后端审批端点、幂等约束和审计记录，4E 页面本身零 POST/PATCH/DELETE。

## 失败、回滚与安全边界

- 健康、事件或 Agent API 任一失败：显示“部分异常来源 API 失败”，仅展示其余可验证数据，不合并默认 0。
- 所有来源为空：显示“真实 API 未报告待处理异常”，不生成 mock 异常。
- Agent detail 或 audit 失败：Sidecar 显示 detail/audit API 失败；不推断审批通过，不展示执行成功。
- 未知 action、无审批、风险未声明、secret 非 `secret_ref`：本页 fail closed，只读展示并拒绝执行；真正执行资格仍只由服务端 TOOL_SPECS、审批和事务边界决定。
- 回滚：移除 `/exceptions` 入口即可恢复原页面；既有 `/events`、`/audit`、`/agent/runs` authority 与数据不变。无需迁移或数据回滚。
- 不新增高风险写动作，不新增 secret 存储，不把 outbox 事件直接当成已完成业务结果。

## 未完成项 / blocker

- 没有跨域通用 rollback API 和统一 action execution API；继续保留为 blocker，不伪造回滚成功。
- Agent 批准/拒绝仍在既有 `/agent/runs/{id}/approve|reject`，本批次不重做审批流程。
- 普通角色无法读取 `/v1/erp/audit` 是既有服务端边界；Sidecar 对普通角色仅显示 Agent detail 中已有 approval 证据。
- 真实登录会话、后端连接和依赖完整的端到端浏览器验证需要在目标环境执行。
