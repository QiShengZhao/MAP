# Agent 工作台租户边界设计

> 目标：把 Agent/workflow 能力从“管理端页面”重新归位为“Agent 基座能力”，Admin 只做平台控制面，ERP 作为商户工作台消费 Agent 基座。

## 1. 背景

当前 `/v1/workflows` 与 `/v1/workflow-runs` 已经按 `tenant_id` 隔离，且写接口使用 `require_admin`（租户 owner/admin），但前端入口放在 console。ERP 的智能体工作台另有一套 `ErpAgentRun` 模型，造成“两套 Agent 执行记录 + workflow 入口错位”。

## 2. 目标边界

- **Admin**：管理整个商城/平台，不负责商户 DAG 编辑。
- **ERP**：商户管理门店，嵌入 Agent 工作台。
- **Agent 基座**：继续拥有 WorkflowEngine、RunQueue、Agent Runtime、Memory、Skills、MCP、Sandbox。

```mermaid
flowchart LR
    Admin[Admin 平台管理端] -->|平台控制| Platform[商城/租户/风控/审计]
    ERP[ERP 商户工作台] -->|门店业务| Platform
    ERP --> Workbench[Agent Workbench UI]
    Workbench --> AgentBase[Agent 基座]
    Platform --> AgentBase
    AgentBase --> Engine[Workflow Engine / RunQueue]
    AgentBase --> Runtime[Agent Runtime / Tools / Memory / Skills / MCP / Sandbox]
```

## 3. API 边界

### 3.1 商户消费 API

新增或规整为 `/v1/erp/agent/*`：

- `GET /v1/erp/agent/workflows`
- `POST /v1/erp/agent/workflows`
- `GET /v1/erp/agent/workflows/{id}`
- `PUT /v1/erp/agent/workflows/{id}`
- `DELETE /v1/erp/agent/workflows/{id}`
- `POST /v1/erp/agent/workflows/{id}/validate`
- `POST /v1/erp/agent/workflows/{id}/runs`
- `GET /v1/erp/agent/workflow-runs`
- `GET /v1/erp/agent/workflow-runs/{run_id}`
- `POST /v1/erp/agent/workflow-runs/{run_id}/cancel`
- `POST /v1/erp/agent/workflow-runs/{run_id}/resume`
- `GET /v1/erp/agent/capabilities`：可用 Agent、Tool、Skill、MCP

### 3.2 平台控制 API

新增 `/v1/platform/agent/*`，使用 `require_platform_admin`：

- `GET /v1/platform/agent/workflows`
- `GET /v1/platform/agent/workflow-runs`
- `POST /v1/platform/agent/workflows/{id}/disable`
- `POST /v1/platform/agent/workflows/{id}/enable`
- `GET /v1/platform/agent/workflow-runs/{run_id}/audit`

平台控制只读跨租户和治理，不编辑 DAG。

## 4. 权限矩阵

| 端 | 角色 | workflow 权限 |
|---|---|---|
| Admin | platform admin | 跨租户查看、停用/恢复、审计 |
| ERP | owner/admin | 创建、编辑、删除、触发、取消、恢复 |
| ERP | member | 查看；是否可触发由租户策略决定 |

现有 `require_admin` 是租户 owner/admin，继续用于 ERP 写接口；平台控制新增 `require_platform_admin`。

## 5. 前端迁移

把 console 的 workflow 页面迁移到 ERP Agent 工作台：

```text
webfront/apps/erp/src/pages/agent/
├── WorkflowListPage.tsx
├── WorkflowEditorPage.tsx
└── WorkflowRunsPage.tsx
```

ERP Agent 工作台改为多 Tab：

```text
Agent 运行 / 编排 / 运行记录 / 记忆
```

console 删除 DAG 编辑，保留平台控制页：

```text
WorkflowGovernancePage：跨租户列表、审计、停用/恢复
```

## 6. 数据流

- ERP 编辑/触发 workflow → `/v1/erp/agent/*` → 现有 `WorkflowEngine` / `RunQueue`。
- Worker 执行 workflow → 写入 `WorkflowRun` / `WorkflowNodeRun`。
- ERP 运行记录轮询 `/v1/erp/agent/workflow-runs`。
- Admin 平台控制读取跨租户 `WorkflowRun`，只读治理。

## 7. 错误处理

- 非租户 owner/admin 调用 ERP 写接口返回 403。
- 平台控制接口缺少 `padm` 声明返回 403。
- 跨租户访问 workflow/run 返回 404。
- 前端复用现有 `ApiClientError` 展示错误。

## 8. 测试策略

- 租户 A 不能访问租户 B 的 workflow/run。
- member 不能创建/编辑，可按策略查看或触发。
- platform admin 可跨租户查看和停用，不能编辑 DAG。
- 现有 workflow 引擎测试保持通过。
- 前端 `tsc --noEmit` 和 ERP build 通过。
