# Thor 前端

Thor 平台前端：终端用户客户端 + 管理员后台 + Agent 控制台。后端保持纯 API（`/v1`、`/internal`），前端独立部署。

```
thor/webfront/
├── packages/shared/     @thor/shared —— 共用：API client、认证、SSE/WS 实时、类型、Tailwind 预设
└── apps/
    ├── client/          终端用户「客户端」  （dev :5173）
    ├── console/         管理员「后台」        （dev :5174）
    └── agent-console/   Agent 控制台
```

## 技术栈

React 18 · TypeScript · Vite · React Router v7 · TanStack Query · Tailwind CSS · npm workspaces。

## 开发

```bash
cd thor/webfront
npm install

# 分别启动（推荐开两个终端）
npm run dev:client     # http://localhost:5173
npm run dev:console    # http://localhost:5174
# 或同时启动
npm run dev
```

两个 dev server 都通过 **Vite proxy** 把 `/v1`、`/internal`、`/healthz`、WebSocket 转发到后端 `http://localhost:8000`（可用 `VITE_API_TARGET` 覆盖）。因此浏览器视角是同源，开发期**无需处理 CORS**。

先启动后端：

```bash
# 在仓库根目录
uvicorn thor.platform.main:app --reload --port 8000
```

## 构建

```bash
npm run build            # 构建全部应用
npm run build:client     # 仅客户端 → thor/platform/static/desktop
npm run build:console    # 仅后台   → thor/platform/static/admin
npm run route-smoke       # 只检查 Thor Console 导航，不导入 Commerce 源码
```

## 部署（分域名）

应用是纯静态产物，部署到独立域名，例如：

| 应用 | 建议域名 | 面向 |
|---|---|---|
| client  | `app.example.com`   | 终端用户：对话、用量、记忆、技能浏览 |
| console | `admin.example.com` | 管理员：运行审计、成员、风控、计费、沙箱、配置 |

构建前用环境变量指定后端 API 域名（分域名时前端与后端不同源）：

```bash
VITE_API_BASE=https://api.example.com npm run build:client
VITE_API_BASE=https://api.example.com npm run build:console
```

后端需把前端域名加入 `CORS_ORIGINS`（生产环境该项必须显式、不能含 `*`）：

```
CORS_ORIGINS=["https://app.example.com","https://admin.example.com"]
```

> 说明：后台应用对**登录用户的角色**做守卫——只有 `owner`/`admin` 能进入，普通 `member` 会看到「无管理员权限」。后端的 `require_admin` / `require_role` 仍是最终权限来源，前端守卫只是体验层。

## 权限与实时

- **认证**：共享登录/注册，JWT + refresh 轮换（access 失效自动刷新）。client 与 console 各用独立的 `localStorage` key，互不串号。
- **实时**：对话页用 SSE（`GET /v1/runs/{id}/stream?token=`）流式渲染 `model.delta` / `tool.call` / `tool.result` / `approval.required` 等事件；另有全功能 `WS /v1/ws` 客户端备用。
- **应用选择**：对话页读取当前租户、当前 Agent 环境下的活跃注册应用，提交消息时必须携带 `application_id`；应用/工作区切换会清除旧 Run 和 Session，会话历史按应用隔离。应用目录不可用时禁止发送。
