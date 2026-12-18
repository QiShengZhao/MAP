# MAP

**Thor** 提供多租户 AI Agent 执行、工作流和数据分析。**Commerce**（`MAPstore`）的买家端是单店跨境独立站，ERP 保留多租户经营和平台管理能力。两套应用可以分别构建和部署，身份、数据库、迁移链与前端依赖各自独立。

[本地启动](#本地启动) · [追踪一次对话](#追踪一次对话) · [追踪一笔订单](#追踪一笔订单) · [店铺与权限](#店铺与权限) · [跨应用连接](#跨应用连接) · [数据库迁移](#数据库迁移) · [排查问题](#排查问题) · [测试与发布](#测试与发布)

## 先看系统边界

```mermaid
flowchart TB
  subgraph C["Commerce · 跨境零售"]
    direction TB
    Web["Shopfront · ERP"] --> GW["Commerce 网关"]
    GW --> I["Identity<br/>账号与授权"]
    GW --> S["Catalog · Order<br/>商品与交易"]
    GW --> O["ERP · Support<br/>经营与客服"]
    I --> IDB[("身份库")]
    S --> SDB[("商品库 · 订单库")]
    O --> ODB[("经营库 · 客服库")]
  end
  subgraph T["Thor · 数据与智能体"]
    direction TB
    UI["Client · Console"] --> API["Platform API"]
    API --> P[("PostgreSQL<br/>Run 与派发记录")]
    API --> M["Data API<br/>指标与报表"]
    P --> W["Redis 队列 → Worker<br/>Agent 与工作流"]
    M --> D[("Doris 分析库")]
  end
  style T fill:transparent,stroke:#548cce
  style C fill:transparent,stroke:#399e89
  classDef thor fill:#e7f1ff,stroke:#3671b9,color:#123862
  classDef shop fill:#def6ee,stroke:#24856e,color:#104f43
  classDef api fill:#235590,stroke:#235590,color:#fff
  classDef gateway fill:#106453,stroke:#106453,color:#fff
  class UI,M,W,P,D thor
  class Web,I,S,O,IDB,SDB,ODB shop
  class API api
  class GW gateway
```

图中展示本地 Compose 的主要请求路径。Commerce 网关将请求交给五个服务，每个服务只写自己的数据库。两个应用之间可按需开通[带权限范围的 HTTP 连接](#跨应用连接)，即使全栈运行，账号和数据仍各自隔离。

| 使用场景 | 浏览器或 API 入口 | 核心代码 |
| --- | --- | --- |
| 发起对话、跟踪任务 | `/desktop/` | [Thor Client](thor/webfront/apps/client/) · [Run API](thor/api/routes_run.py) |
| 管理平台用户、计费、日志、健康与审计 | `/admin/` | [Thor Console](thor/webfront/apps/console/src/navigation.tsx) · [平台路由](thor/platform/api/) |
| 查询指标、血缘、数据质量与报表 | `/v1/metrics`、`/v1/data-catalog/assets` | [数据服务](thor/data/analytics/) · [分析仓库](thor/analytics/) |
| 选购商品、比较商品、结算和查单 | `/store/`，支持桌面和移动浏览器 | [浏览与筛选](#买家端浏览与筛选) · [从店铺到结账](#从店铺到结账) · [商品与交易](#追踪一笔订单) |
| 管理商品、库存、采购与履约 | `/erp/`，仅支持桌面浏览器 | [ERP 桌面工作台](#erp-桌面工作台) · [ERP 前端](MAPstore/webfront/apps/erp/) · [经营服务](MAPstore/services/shop_erp/) |
| 审核店铺、管理账号、支付与提现 | `/erp/store?tab=shops`，使用 Commerce 管理账号 | [店铺与权限](#店铺与权限) · [管理路由](MAPstore/gateway/app.py) |

ERP 编辑器的移动预览展示**买家商城**。Thor Console 只管理 Thor 资源。[Agent Console 原型](thor/webfront/apps/agent-console/)尚未挂载为独立入口。

## 本地启动

在仓库根目录用 **Bash** 执行命令。准备 Python 3.12、Node.js 22.12+、npm 和 Docker Compose 插件。只改页面时可直接跳到[前端开发](#前端开发)连接已有后端。只检查构建依赖时可直接运行[镜像与工作流回归](#镜像与工作流回归)。

### 1 选择运行模式

| 模式 | Compose 文件 | 配置模板 | 宿主机入口 |
| --- | --- | --- | --- |
| `thor` | [docker-compose.thor.yml](docker-compose.thor.yml) | [thor/.env.example](thor/.env.example) | `127.0.0.1:8000` → Thor `api`，根路径转到 `/site/` |
| `shop` | [docker-compose.shop.yml](docker-compose.shop.yml) | [MAPstore/.env.example](MAPstore/.env.example) | `127.0.0.1:8000` → Commerce 网关 `api`，根路径转到 `/store/` |
| `full` | [docker-compose.yml](docker-compose.yml) | [.env.example](.env.example) 和 Thor 模板 | Thor `api` 在 `8000`，Commerce `shop-gateway` 在 `8001` |

三个组合会占用部分相同的宿主机端口，联调请直接选 `full`。Commerce 单独启动自带 Identity、独立 Redis 和五个 PostgreSQL 库，无需预先启动 Thor、Agent Worker 或 Doris。

以下命令面向新环境。修改第一行后，在**同一个终端**完成配置、迁移与启动。函数 `map_compose` 用项目名隔离不同模式的数据卷。已有环境请沿用原项目名和配置，历史混合库先看[数据库迁移](#数据库迁移)。

```bash
map_mode=thor   # 可选 thor、shop、full
case "$map_mode" in
  thor) map_file=docker-compose.thor.yml ;;
  shop) map_file=docker-compose.shop.yml ;;
  full) map_file=docker-compose.yml ;;
esac

# 只创建所选模式需要的文件，保留已有配置
if [ "$map_mode" != shop ]; then
  export THOR_ENV_FILE=.env.thor.local
  test -f "$THOR_ENV_FILE" || cp thor/.env.example "$THOR_ENV_FILE"
fi
if [ "$map_mode" = shop ]; then
  test -f .env.shop.local || cp MAPstore/.env.example .env.shop.local
fi
if [ "$map_mode" = full ]; then
  test -f .env.full.local || cp .env.example .env.full.local
fi

map_compose() {
  docker compose -p "map-$map_mode" --env-file ".env.$map_mode.local" -f "$map_file" "$@"
}
```

### 2 配置凭据

| 模式 | 编辑以下本地文件 | 生效范围 |
| --- | --- | --- |
| `thor` | `.env.thor.local` | Compose 变量和 Thor 容器运行环境 |
| `shop` | `.env.shop.local` | Commerce 各服务按需读取配置 |
| `full` | `.env.full.local` 和 `.env.thor.local` | 前者提供 Compose 变量，后者供 Thor 容器加载 |

`--env-file` 为 Compose 做变量替换。`THOR_ENV_FILE` 将 Thor 的运行配置从默认的 `thor/.env` 指向本地副本。全栈模式下，两份文件的 Thor `DATABASE_URL` 和 `JWT_SECRET` 应保持一致。根模板有两行 `COMMERCE_OTP_PEPPER`，请在本地副本中只保留一个有效值，避免后面的空值覆盖配置。

<details>
<summary><strong>配置清单</strong> · 数据库、签名密钥、邮件、对象存储与售后</summary>

| 范围 | 启动前要检查的内容 |
| --- | --- |
| Thor | 配置运行角色的 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET`、`INTERNAL_TOKEN` 和 `S3_*`。本地默认 `THOR_AGENT_ENV=sim`，生产要求 `prod`。对话还需要当前租户和环境下已激活的应用以及可用的模型渠道。 |
| Commerce 身份 | 设置独立的 `COMMERCE_JWT_KEYS`（JSON 对象，键为密钥 ID，每个密钥至少 32 字节）、`COMMERCE_JWT_ACTIVE_KID`、`COMMERCE_INTERNAL_TOKEN` 和至少 32 字节的 `COMMERCE_OTP_PEPPER`。填入核对过的 `COMMERCE_PLATFORM_TENANT_ID`，该变量本身不会创建租户。 |
| Commerce 邮件 | 配置 `COMMERCE_SMTP_HOST`、端口 465 或 587、发件地址和所需的成对账号密码。Identity 就绪检查要求有效的 SMTP 配置，生产 Order 还检查 `COMMERCE_PLATFORM_ADMIN_EMAILS`。 |
| Commerce 数据库 | 设置 `COMMERCE_IDENTITY_DB_ADMIN_PASSWORD`，替换 Catalog、Order、Support、ERP 的示例管理员密码。核对五组 `*_DATABASE_ADMIN_URL` 与 `*_DATABASE_URL`，分别供迁移和运行使用。容器内用数据库服务名和端口 `5432`。 |
| Commerce 存储与售后 | 设置 `COMMERCE_S3_ENDPOINT`、`COMMERCE_S3_ACCESS_KEY`、`COMMERCE_S3_SECRET_KEY` 和 `COMMERCE_S3_BUCKET`。单独设置至少 32 字节的 `COMMERCE_AFTER_SALES_HMAC_KEY`，`COMMERCE_AFTER_SALES_REPLAY_REDIS_URL` 必须与身份 Redis 隔离。 |

模板包含空值和开发占位符。仓库忽略 `.env.*.local`，不要把实际凭据写入模板、提交记录或诊断输出。支付、提现、物流和跨应用连接各自需要额外配置。

</details>

### 3 检查配置并迁移空库

```bash
map_compose config --quiet
```

如果缺少必填变量，先按提示补齐。`--quiet` 避免在终端输出完整配置。解析成功后仍需验证数据库连接、服务凭据和上游状态。

**`thor` 和 `full` 需要显式运行迁移。** 在当前终端将管理员连接串赋给临时变量 `THOR_MIGRATION_URL`。内置 PostgreSQL 使用 `postgresql+asyncpg://agent_admin:<密码>@postgres:5432/agent_platform`。下面的命令只给迁移容器传入该连接串，日常运行继续使用权限受限的账号。

```bash
map_compose --profile platform-tools run --rm --build \
  -e DATABASE_URL="${THOR_MIGRATION_URL:?请先设置 Thor 迁移连接串}" platform-db-migrate
```

**`shop` 和 `full` 的 Commerce 迁移由 Compose 安排。** 启动时，五个服务等待各自的[迁移任务](#数据库迁移)完成，网关等待五个上游就绪。

### 4 构建页面与镜像

先按模式构建静态资源。两套前端各有锁文件和 `packages/shared`，镜像从各自的输出目录复制页面。

```bash
(
  set -e
  case "$map_mode" in
    thor) fronts=(thor/webfront) ;;
    shop) fronts=(MAPstore/webfront) ;;
    full) fronts=(thor/webfront MAPstore/webfront) ;;
  esac
  for frontend in "${fronts[@]}"; do
    npm --prefix "$frontend" ci --ignore-scripts
    npm --prefix "$frontend" run build
  done
)
```

确认所选前端都构建成功后启动服务。

```bash
map_compose up -d --build
map_compose ps -a
```

等待 `ps` 显示入口健康，再请求就绪探针。`curl` 的退出码为 0 表示请求成功。

```bash
curl -fsS http://127.0.0.1:8000/readyz
# 仅 full 模式还需检查 Commerce
if [ "$map_mode" = full ]; then
  curl -fsS http://127.0.0.1:8001/readyz
fi
```

只调试 Thor 执行链路时，可以在 `thor` 或 `full` 下用 `map_compose up -d --build api agent worker scheduler` 启动核心进程及其依赖。结束调试时执行 `map_compose down`，保留数据卷。切换模式前先停掉旧组合。

### 前端开发

已在上一步安装依赖时，可以直接启动 Vite。若单独开发前端，先在所选工作区执行 `npm ci --ignore-scripts`。

| 页面 | 开发命令 | Vite 默认地址 | 镜像读取的构建目录 |
| --- | --- | --- | --- |
| Thor Client | `npm --prefix thor/webfront run dev:client` | `http://localhost:5173/desktop/` | `thor/platform/static/desktop/` |
| Thor Console | `npm --prefix thor/webfront run dev:console` | `http://localhost:5174/admin/` | `thor/platform/static/admin/` |
| ERP | `npm --prefix MAPstore/webfront run dev:erp` | `http://localhost:5175/` | `MAPstore/static/erp/` |
| Shopfront | `npm --prefix MAPstore/webfront run dev:shopfront` | `http://localhost:5180/store/` | `MAPstore/static/store/` |

每个开发服务器占用一个终端，默认将 API 请求代理到 `http://localhost:8000`。**全栈开发时，Commerce 的两个前端要指向 8001**，否则登录请求会发给 Thor。

```bash
VITE_API_TARGET=http://127.0.0.1:8001 npm --prefix MAPstore/webfront run dev:erp
# 另开一个终端
VITE_API_TARGET=http://127.0.0.1:8001 npm --prefix MAPstore/webfront run dev:shopfront
```

修改页面请编辑 `webfront/` 下的源码。`npm run build` 会重写对应的静态目录，构建镜像时再复制这些文件。[Shopfront 构建配置](MAPstore/webfront/apps/shopfront/vite.config.ts) 会禁用本地模拟数据并检查产物。

[ERP 静态入口](MAPstore/services/shop_erp/main.py)为首页和深链接返回 `Cache-Control: no-cache`，浏览器再次打开页面时会校验 HTML 版本，避免沿用指向旧脚本的入口。带哈希的 JS、CSS 文件沿用原缓存策略。

本地测试分析偏好时，浏览器的协议、主机和端口要与 Order 服务的 `CORS_ORIGINS` 中某一项完全匹配。例如，浏览器打开 `http://localhost:5180/store/` 时，开发环境应明确允许 `http://localhost:5180`。仅配置 `VITE_API_TARGET` 不会改变浏览器的来源。[授权接口](MAPstore/services/shop_order/api.py)会拒绝来自未配置来源的写入，买家仍可继续购物。

提交前在仓库根目录执行以下检查。

```bash
frontend=thor/webfront   # Commerce 选择 MAPstore/webfront
npm --prefix "$frontend" run typecheck
npm --prefix "$frontend" run route-smoke
npm --prefix "$frontend" run test:boundary
npm --prefix "$frontend" run build
```

## 追踪一次对话

[提交与订阅](#从提交消息到收到事件) · [委派与恢复](#agent-委派与恢复) · [指标与数据质量](#从运行事件到分析指标)

在 Thor 中，一次消息请求创建一个 **Run**。同一会话可以承载多次执行。排查某次失败用 `run_id`，继续对话用 `session_id`，断线续读用事件序号 `seq`。

### 从提交消息到收到事件

登录后，先用 `GET /v1/applications` 选择当前租户、当前 `THOR_AGENT_ENV` 下的活跃应用。向 `POST /v1/messages` 提交下面的字段，将占位符换成真实 ID。续聊时再携带原 `session_id`。

```json
{
  "application_id": "<application_id>",
  "workspace_id": "<workspace_id>",
  "content": "列出这个工作区中我可以使用的工具"
}
```

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant A as 平台 API
    participant D as PostgreSQL
    participant Q as Redis
    participant W as Worker
    C->>A: POST /v1/messages
    A->>A: 校验访问权限与配额
    A->>D: 同一事务写入消息、Run<br/>调用记录与派发记录
    D-->>A: 提交成功
    A->>Q: 尝试派发任务和代次
    A-->>C: run_id 和 session_id
    opt 派发中断或失败
        Note over D,Q: 调度器补发到期记录
    end
    Q-->>W: 投递任务
    W->>Q: 获取锁
    W->>D: 核对本次派发代次
    W->>D: 保存状态、检查点与事件序号
    C->>A: 订阅或续读事件
    A->>D: 查找后续事件
    A-->>C: 按序回放
    opt 执行仍在继续
        Q-->>A: 发布新事件
        A-->>C: 推送新事件
        Note over A,D: 订阅空闲时回查数据库
    end
```

- **创建与派发**　[HTTP](thor/api/routes_run.py) 与 [WebSocket](thor/platform/api/routes_ws.py) 的 `/v1/ws` → `message.create` 共用[创建逻辑](thor/execution/run_creation.py)。`ExecutionInvocation` 记录调用关系，`ExecutionDispatchOutbox` 保存尚需派发的任务。即使 Redis 暂时不可用，[调度器](thor/scheduling/dispatch_outbox_job.py)仍可通过[派发器](thor/execution/dispatch_outbox.py)补发到 `agent:run:queue`。
- **执行与查询**　[Worker](thor/execution/worker.py) 忽略旧代次的派发，按任务类型调用 [Runner](thor/execution/runner.py) 或 [Workflow](thor/execution/workflow.py)。`GET /v1/runs/{run_id}` 返回状态、用量和错误。取消用 `POST /v1/runs/{run_id}/cancel`。
- **恢复连接**　[事件流](thor/api/routes_stream.py)使用 `GET /v1/runs/{run_id}/stream`。若最后收到 `id: 42`，重连时带上 `Last-Event-ID: 42`，从 `seq > 42` 继续。[SSE 鉴权](thor/api/deps.py)要求 `token` 查询参数，常规 HTTP 请求使用 Bearer 令牌。分享日志时请隐藏完整订阅地址。

### Agent 委派与恢复

同一轮对话中，移交控制权和请求协作有不同的恢复方式。下面以 Agent 工具调用为例。

```mermaid
flowchart TB
  Call{"工具调用"}
  Call -->|transfer_to_*| Transfer["切换当前 Agent<br/>沿用同一个 Run"]
  Call -->|ask_agent_*| Save["保存工具调用位置<br/>tool_call_id 与游标"]
  Save --> Child["创建子 Run 和等待记录<br/>父 Run 进入<br/>waiting_children"]
  Child --> Judge{"等待如何结束"}
  Judge -->|子任务进入终态| Settle["记录成功、失败或取消结果"]
  Judge -->|达到截止时间| Timeout["记录 timed_out"]
  Settle --> Resume["校验父子关系与代次<br/>重新派发父 Run"]
  Timeout --> Resume
  Resume --> Consume["回到原工具调用位置<br/>消费等待结果"]
  Transfer --> Next["继续执行循环"]
  Consume --> Next
  classDef active fill:#e7f1ff,stroke:#3671b9,color:#123862
  classDef pending fill:#fff2d6,stroke:#b6791a,color:#663800
  classDef done fill:#def6ee,stroke:#24856e,color:#104f43
  class Save,Transfer,Consume,Resume active
  class Child,Judge,Timeout pending
  class Next done
```

排查 `waiting_children` 时，先按父 Run 和 `tool_call_id` 找到[等待记录](thor/execution/waits.py)，再检查子 Run、截止时间和恢复代次。父任务等待时无需占用 Worker。恢复依据保存在数据库中的[委派关系](thor/execution/delegation.py)和[检查点](thor/runtime/state.py)。可对照[委派回归](thor/tests/runtime_regression/test_agent_delegation_runner.py)、[等待回归](thor/tests/runtime_regression/test_execution_waits.py)、[派发回归](thor/tests/runtime_regression/test_execution_dispatch_outbox.py)和 [PostgreSQL 行锁并发测试](thor/tests/runtime_regression/test_execution_waits_postgresql.py)。

<details>
<summary>修改 Thor 时如何选择代码入口</summary>

| 要修改的行为 | 从这里开始 |
| --- | --- |
| 用户可调用的接口 | [Platform API](thor/platform/main.py) 挂载对话、工作流与数据路由 |
| 控制面与内部连接器 | [Agent 服务](thor/main.py) 在 Compose 内部运行，宿主机通过平台入口访问公开能力 |
| 执行语义、工具调用、工作流编排 | [引擎契约](thor/engine/contracts.py) · [执行循环](thor/engine/loop/) · [工作流依赖与检查点](thor/execution/workflow.py) |
| 模型路由、预算、审批、MCP、沙箱 | [LLM 运行时](thor/llm_runtime/) |
| 用户、工作区、会话与执行记忆 | [记忆服务](thor/memory/service.py) |
| 评测、实验、偏好与训练 | [Intelligence](thor/intelligence/) |

</details>

### 从运行事件到分析指标

`EVENT_BUS` 控制[运行事件的发布方式](thor/data/eventbus/bus.py)，默认值为 `redis`。Worker 的任务队列与这里的事件通道分开。即使客户端能实时看到回复，分析仓库也可能尚未收到事件。

```mermaid
flowchart TB
  E{"EVENT_BUS"}
  E -->|redis| R["Redis 实时通道"]
  E -->|kafka| K["Kafka · run-events"]
  K --> B["event-relay"]
  B --> R
  R --> UI["SSE 与 WebSocket"]
  B -.->|开启 JSON 镜像| J["run-events-json"]
  K --> A["audit-writer"]
  A --> PG[("PostgreSQL<br/>RunEvent")]
  J --> F["Flink 按租户聚合<br/>1 分钟窗口"]
  F --> M["risk-metrics"]
  M --> Risk["risk-consumer"]
  J --> L["Doris Routine Load"]
  M --> L
  L --> D[("thor_analytics")]
  P["PostgreSQL 批同步"] -.->|核对源表后| D
  D --> API["Data API · 指标与报表"]
  classDef stream fill:#e7f1ff,stroke:#3671b9,color:#123862
  classDef storage fill:#def6ee,stroke:#24856e,color:#104f43
  class K,A,B,J,F,M stream
  class PG,L,D,API storage
```

1. **审计与回放**　Kafka 模式下，[audit-writer](thor/data/eventbus/audit_consumer.py)按事件 ID 去重，将一批 `RunEvent` 写入 PostgreSQL 后提交消费位点。若实时回复正常但历史回放缺失，先查这个消费者。
2. **实时链路**　开启 `RELAY_MIRROR_JSON` 后，[event-relay](thor/data/eventbus/relay_consumer.py) 才会同时写入 `run-events-json`。[Flink 作业](thor/flink/risk_job.py)用消息中的 `ts_ms` 分配事件时间，按租户划分左闭右开的 1 分钟窗口。水位线允许 10 秒乱序，空闲 30 秒的输入不再拖住其他输入。窗口关闭后，[七项指标](thor/flink/metrics_transform.py)各写一条 JSON 到 `risk-metrics`，供[风控消费者](thor/data/eventbus/risk_consumer.py)评估。写入采用至少一次投递，恢复时可能重发。
3. **分析入库**　核对 [Doris 表结构](thor/analytics/ddl/)及 [Routine Load 任务](thor/analytics/ingest/routine_load.py)。`domain-events` 使用 Avro 时，先经[领域事件桥接](thor/analytics/ingest/domain_events_bridge.py)转换成 JSON。
4. **查询与治理**　从[指标注册表](thor/platform/api/routes_metrics.py)查 `/v1/metrics`，用 [Data API](thor/data/analytics/data_api.py)核对租户与环境。再到[数据目录](thor/platform/api/routes_data_platform.py)查看资产血缘、`/v1/data-quality/rules` 和 `/v1/data-quality/results`。`/v1/data/reports/subscriptions` 的订阅记录归 Thor 平台库。

> [!IMPORTANT]
> [批同步脚本](thor/analytics/ingest/pg_sync.py)仍会查询 `orders`、`order_items` 等历史业务表，Thor 新库迁移链不创建这些表。接入商城报表前应核对数据来源、同步日志和 `analytics_pg_sync` 心跳。

## 追踪一笔订单

[浏览与筛选](#买家端浏览与筛选) · [搜索与比较](#搜索与商品比较) · [结算时序](#从报价到下单) · [库存核对](#库存为何要核对两次) · [取消后收款](#取消后又收到付款怎么办) · [店铺与权限](#店铺与权限) · [ERP 工作台](#erp-桌面工作台)

买家在 Shopfront 浏览本店商品，选择规格和目的地，核对库存与费用后结账。商品标价、服务端确认的到岸总价和支付渠道确认的到账状态，分别由不同步骤产生。

### 买家端浏览与筛选

[首页](MAPstore/webfront/apps/shopfront/src/App.tsx)使用默认自营店的已发布装修。没有可用装修时显示[基础首页](MAPstore/webfront/apps/shopfront/src/components/home.tsx)，横幅下展示分类和最新商品。快捷栏跳过商品数明确为 0 的分类，优惠和评分专区按实际数据展示。首次访问可同意或拒绝可选分析，之后可从页头重新设置。

| 买家操作 | 桌面和手机上的行为 |
| --- | --- |
| 找商品 | [页头](MAPstore/webfront/apps/shopfront/src/components/layout.tsx)提供全站搜索、语言和配送目的地。手机浏览页另有首页、全部分类、购物车和账户底栏。详情和结账页为购买操作留出空间。 |
| 缩小范围 | [筛选与排序](MAPstore/webfront/apps/shopfront/src/components/catalog-controls.tsx)在桌面直接生效。手机可在抽屉中调整条件，应用后生效，关闭则放弃草稿。可以逐项移除条件，只有一页时隐藏分页。 |
| 比较与加购 | [商品卡](MAPstore/webfront/apps/shopfront/src/components/ui.tsx)展示价格和库存信息。有有效评分和评价数才展示星级。需要选规格时进入详情，支持直接加购的商品打开购物车确认。缺图与图片加载失败分开提示。 |
| 返回结果 | 关键词、筛选和排序随列表网址保留。从详情使用浏览器后退时，在当前页面会话中恢复列表滚动位置。未命中时将推荐与实际搜索结果分开展示。 |

### 语言、配送地与币种

买家可以从页头选择 22 种语言。优先使用买家保存的选择。首次访问时先读取入口链接中有效的 `lang` 提示，再匹配浏览器语言，最后回退到英语。链接提示不会写入买家偏好。`zh-Hant`、`zh-HK`、`zh-MO`、`zh-TW` 使用繁体中文，手机页头用“简”和“繁”区分两种中文。阿拉伯语和希伯来语使用从右向左的布局。

| 切换语言时 | 处理方式 |
| --- | --- |
| 页面和请求 | [语言设置](MAPstore/webfront/apps/shopfront/src/i18n/locale.ts)统一页面语言、接口的 `lang` 参数和 `Accept-Language` 请求头。新词典加载完成再切换，较早发出的下载请求不会覆盖后续选择。 |
| 配送与结账 | [配送目的地](MAPstore/webfront/apps/shopfront/src/i18n/markets.ts)按当前语言显示名称。切换语言只改变金额和日期的显示格式，保留目的地代码、商品币种、购物车分组和已填地址。是否可配送及最终费用仍以服务端报价为准。 |
| 界面与内容 | [界面词典](MAPstore/webfront/apps/shopfront/src/i18n/)覆盖导航、选购、结账、订单和客服。商品、分类、文章和已发布的装修内容由服务端提供，缺少对应译文时可能显示原文。 |

遇到混合语言时，可先检查页面的 `<html lang>` 和商品请求的 `lang` 是否一致，再对照响应中的 `name`、`description` 和页面文字。界面词条完整性、商家数据的翻译覆盖率和译文质量需要分别检查。

### 从店铺到结账

买家端固定使用[默认自营店](MAPstore/webfront/apps/shopfront/src/lib/single-store.ts) `platform`。桌面和手机均无商家目录、分店入口、切换店铺或跨店报价。ERP 的店铺管理、历史订单和已有商家数据保留。装修编辑器可预览被授权店铺的商品，预览卡片不提供购买操作。

| 页面 | 可以查看或操作的内容 |
| --- | --- |
| [本店商品](MAPstore/webfront/apps/shopfront/src/pages/shop.tsx) `/store/shop` | 从首页、分类菜单或搜索框进入。筛选、排序和推荐只使用本店在售商品，可加入对比。品牌志和售后政策分别使用 `/store/journal` 和 `/store/returns`。 |
| [商品详情](MAPstore/webfront/apps/shopfront/src/pages/shop.tsx) `/store/product/:slug` | 商品价、库存和配送条件集中展示。可就地更改目的地，查看运费、税费和清关费。缺图时显示占位提示。滚过购买区后，底部加购栏沿用所选规格和数量，客服入口留在页头。 |
| [心愿单](MAPstore/webfront/apps/shopfront/src/pages/content.tsx) `/store/wishlist` | 游客收藏保存在本机。登录后合并到当前账号，未同步成功的项目按账号保留，可手动重试。 |
| [购物车](MAPstore/webfront/apps/shopfront/src/components/cart-lines.tsx) `/store/cart` | 同币种的本店商品合并结账。若商品使用不同销售币种，按币种分别显示件数和小计，每组独立确认运费和税费。 |
| [结账](MAPstore/webfront/apps/shopfront/src/pages/shop.tsx) `/store/checkout?group=…` | 在地址表单前展开商品明细，核对商品、数量、币种和小计。表单保留字段名和自动填充提示。可重新核对价格与库存，遇到价格变更需确认，库存不足需调整数量。 |

**旧链接**　`/store/shops`、外店地址和带外店 `shop` 参数的商品链接会返回本店商品列表，避免误打开本店的同名商品。旧平台店商品链接会去掉 `shop`，保留规格等参数。平台店原有的文章和退货政策链接也会跳转到对应的单店页面。

**旧数据**　[购物车](MAPstore/webfront/apps/shopfront/src/lib/cart-groups.ts)、浏览记录、对比列表和待确认的结账信息只使用本店数据。旧的外店购物车记录保留在原存储中，不计入件数、报价或结账。[心愿单迁移](MAPstore/webfront/apps/shopfront/src/api/wishlist.ts)仅导入接口确认属于本店的在售商品，外店和暂时下架的记录保留在旧存储中。

**收藏接口**　游客通过 `POST /v1/shop/wishlist/products?shop=platform` 分批查询，每次最多 100 个 `product_ids`。登录后的收藏读写也携带 `shop=platform`，服务端同时校验买家和店铺归属。`GET /v1/shop/wishlist?shop=platform` 保留本店已下架商品的收藏 ID，仅展示在售商品卡。

**费用与提交**　商品小计只计算当前组的商品。更换目的地、规格、数量或币种后重新请求[配送报价](MAPstore/webfront/apps/shopfront/src/api/shipping-quote.ts)。未选择目的地、不可配送、报价失败分别提示，未知费用不会显示为免运费。只有服务端报价与商品小计一致、费用完整且价格和库存复核通过，才显示当前应付金额。地址不完整、无可用支付方式或存在未解决的结账冲突时仍会阻止提交。订单创建与重试规则见[从报价到下单](#从报价到下单)。

### 单店推荐、无障碍与搜索收录

**回访推荐**　[基础首页](MAPstore/webfront/apps/shopfront/src/components/shopping.tsx)会将最近浏览的最多 12 个商品 ID 合并为一次本店查询，复用公开商品卡接口，不写入收藏。浏览器用首页已有的新品、优惠和评分商品[计算推荐顺序](MAPstore/webfront/apps/shopfront/src/lib/recommendations.ts)。同分类优先，其次是同一上级分类，再结合浏览顺序、次数和同币种价格差排序。最多展示 6 件，排除已看、已加购、重复、缺货和店铺归属不明的商品。

没有相关商品时不显示推荐。清除本店浏览记录会同时移除推荐，保留旧外店记录。已发布的装修首页沿用 ERP 编排。首图按屏幕尺寸选择资源并提高请求优先级，商品图仍按需加载。

**键盘操作**　首次按 `Tab` 可跳到主内容。桌面分类按钮支持 `↓` 打开菜单，`Esc` 返回。手机菜单、筛选框和购物车打开时限制焦点范围，关闭后恢复到触发控件。固定顶栏和购买栏为键盘焦点留出空间。站点保留系统的减少动画和高对比度偏好。

**收录与分享**　[Catalog](MAPstore/services/shop_catalog/seo.py)和[买家前端](MAPstore/webfront/apps/shopfront/src/seo/useSeo.ts)统一使用 `/store/product/{slug}` 作为商品规范网址。站点地图只列出自营店商品，语言链接只列出已有译名的语种。爬虫可直接读取商品 HTML，分享链接可按规格展示价格、库存和图片。搜索、购物车、结账、账号和预览等页面通过前端标记为 `noindex`。旧服务端入口 `/shop/{外店}` 和带外店参数的 `/product/{slug}` 返回 404，避免重名商品串店。

部署时将 Catalog 的 `PUBLIC_BASE_URL` 与前端构建时的 `VITE_SITE_URL` 指向同一公开站点源。未指定后者时前端使用当前域名。首页和商品页区分浏览器与爬虫响应，代理缓存应保留 `Vary: User-Agent`。

### 自营店转化分析

[买家端统计](MAPstore/webfront/apps/shopfront/src/lib/analytics.ts)在服务端确认授权后启用。授权未知或被拒绝时不发送，撤回后清除统计会话 ID。搜索统计只上报结果数量和点击的商品 ID，不传搜索原文、网址参数或来源页。商品和结账事件的店铺归属由服务端核验。

[只读报表](MAPstore/scripts/shopfront_conversion.py)直接查询 Order 的 `analytics_events`，将已授权的本店样本分为桌面、手机和平板三组。每次展示最多记一次转化，动作须在同一设备类型和会话中发生，晚于对应展示，且间隔不超过 30 分钟。连续多次展示以最近一次为准。

| 指标 | 分母 | 转化动作 |
| --- | --- | --- |
| 搜索后商品点击率 | 搜索结果加载成功次数，含零命中 | 点击搜索结果中的商品 |
| 详情加购率 | 本店商品详情浏览次数 | 在详情页加购同一商品，列表快捷加购不计入 |
| 购物车进入结账率 | 非空购物车页面或抽屉展示次数 | 所选商品组通过购物车复核并进入结账 |

在仓库根目录使用具备读取权限的 Order 连接，配置 `ORDER_DATABASE_URL`、`COMMERCE_PLATFORM_TENANT_ID` 和目标 `ENV`。`production` 对应事件表的 `prod`。默认统计最近 7 天，指定时间时使用 UTC 左闭右开区间。

```bash
python -m MAPstore.scripts.shopfront_conversion
python -m MAPstore.scripts.shopfront_conversion --since 2026-12-01 --until 2026-12-08
```

输出包含展示数 `denominator`、转化数 `conversions` 和比率 `rate`，没有样本时比率为 `null`。报表只输出汇总值。比较不同版本时需对齐统计时段和设备类型，并关注样本量与授权比例。

### 网关分发

本地 [Commerce 网关](MAPstore/gateway/app.py)按路径选择上游。尤其要注意 `/v1/erp/*`，最终处理请求的服务取决于业务对象。

| 服务 | 数据归属与典型请求 |
| --- | --- |
| [Identity](MAPstore/identity/app.py) | 账号、租户、成员、会话和平台管理授权。经 `/v1/auth/*` 登录，使用 Commerce JWT，并核对撤销、禁用和成员状态。 |
| [Catalog](MAPstore/services/shop_catalog/main.py) | 商品、分类、评价、店铺、店面内容与报价。买家列表请求使用 `/v1/shop/marketplace/products?shop=platform`，单品、评价和问答也限定在默认自营店。 |
| [Order](MAPstore/services/shop_order/api.py) | 结算报价、订单、支付、退款、退货、发货与提现。负责 `/v1/shop/quote` 和 `/v1/shop/orders`。 |
| [ERP](MAPstore/services/shop_erp/main.py) | 库存、采购、客户、承运商和履约。处理 `/v1/merchant/*` 和大部分 `/v1/erp/*`。店面、商品模型、UGC 与内容治理由网关分发给 Catalog。 |
| [Support](MAPstore/services/shop_support/main.py) | 买家联系与客服工作台，处理 `/v1/shop/contact` 和 `/v1/support/*`。 |

### 搜索与商品比较

[商品列表](MAPstore/services/shop_catalog/api.py)先确定默认店铺，再计算分页、搜索建议、库存、品牌和属性选项。`q` 指定关键词，`category` 指定分类，`sort` 和 `page` 控制排序与分页。以下请求在 `shop` 或 `full` 模式下按价格升序读取本店的前五件美元商品。

```bash
shop_api=http://127.0.0.1:8000
if [ "$map_mode" = full ]; then shop_api=http://127.0.0.1:8001; fi
curl -fsSG "$shop_api/v1/shop/marketplace/products" \
  --data-urlencode "shop=platform" --data-urlencode "currency=USD" \
  --data-urlencode "page=1" \
  --data-urlencode "sort=price_asc" --data-urlencode "page_size=5"
```

**升级顺序**　先更新 Catalog，再发布 Shopfront。文章关联商品使用 `shop=platform&same_shop_only=true`。共享的 Commerce API 保留原多店调用方式，其他客户端省略 `shop` 仍可访问全平台公开目录。独立站商品对比只比较本店商品，不调用跨店报价接口。此变更无需数据库迁移。

### 从报价到下单

**报价是结算的输入。** 前端将 `GET /v1/shop/quote` 返回的 `quote_id` 和完整 `quote_snapshot` 原样提交给 `POST /v1/shop/orders`。同一次结算的多次重试建议使用固定的 `Idempotency-Key`，最多 64 个字符。省略该请求头时，服务端为每次请求生成新键。

```mermaid
sequenceDiagram
    autonumber
    participant B as Shopfront
    participant O as Order
    participant C as Catalog
    participant P as 支付渠道
    participant E as ERP
    B->>O: 请求单店到岸报价
    O-->>B: 报价 ID 与快照
    B->>O: 提交订单与幂等键
    alt 已有订单且请求摘要一致
        O-->>B: 重放原订单
    else 已有订单但请求内容改变
        O-->>B: 409 键冲突
    else 新订单
        O->>O: 核实报价和支付渠道
        O->>O: 保存结算进度
        O->>C: 逐行预留库存
        C-->>O: 确认预留
        O->>P: 创建托管支付会话
        alt 会话创建失败
            O->>C: 尝试释放库存
            Note over O,C: 维护任务核对与补偿
        else 取得支付链接
            P-->>O: checkout_url
            O->>O: 提交订单和待投递记录
            O-->>B: 订单号和支付链接
            O-)E: 提交后异步投递库存变动
        end
    end
```

| [Order 返回](MAPstore/services/shop_order/api.py) | 客户端下一步 |
| --- | --- |
| `422 quote_required` 或 `quote_invalid` | 重新获取服务端报价，核对提交的 `quote_id` |
| `422 quote_snapshot_required` | 补齐服务端返回的完整快照 |
| `409 quote_stale` | 重新报价，让买家确认新金额后提交新的结算请求 |
| `422 fee_quote_incomplete` | 查看 `detail.missing`，等待税费、关税和清关费确认，保留未知费用的状态 |
| 幂等键冲突 `409` | 核实原订单。网络重试保留原键和原请求体，修改了购物内容的结算使用新键 |
| 已返回 `order_no` 和 `checkout_url` | 保存订单号，访客首次成功时还需保存 `guest_token`。重放不会再次签发访客令牌。支付结果以订单状态为准 |

### 库存为何要核对两次

**Catalog 管理可售量。** [结算流程](MAPstore/services/shop_order/api.py)先持久化跨服务操作的进度（`CheckoutSaga`），在 `reserving` 阶段保存操作键，再按商品或规格预留库存。中断后，[维护任务](MAPstore/services/shop_order/maintenance.py)据此核对远端操作、执行补偿或转入 `manual_review`。

**ERP 记录经营库存。** Order 在同一次数据库提交中保存订单、明细、`order.created` 和库存待投递记录。提交后，[库存投递任务](MAPstore/services/shop_order/erp_stock_outbox.py)异步通知 ERP。投递失败按退避策略重试，处理超过 5 分钟的记录可以被重新领取，失败达到 20 次转为 `dead`。查账时用 `order_id` 和操作键关联两端记录，避免重复扣减。

### 取消后又收到付款怎么办

[订单状态机](MAPstore/services/shop_order/order_statemachine.py)按当前状态做条件更新。买家取消、超时任务和支付回调可能同时操作一笔订单。以下是 [Order 支付确认](MAPstore/services/shop_order/api.py)处理待付款和已取消订单的分支。

```mermaid
flowchart TB
  Pay["收到支付确认"] --> Facts{"支付凭据有效？"}
  Facts -->|否| Reject["拒绝确认<br/>保留原状态"]
  Facts -->|是| Read{"读取订单状态"}
  Read -->|pending_payment| Update["按原状态更新为已付"]
  Update -->|并发冲突| Read
  Update -->|成功| Paid["paid · 已付款"]
  Read -->|cancelled| Reserve{"重新扣库存成功？"}
  Reserve -->|是| Paid
  Reserve -->|否| Refund{"全额退款已确认？"}
  Refund -->|是| Closed["refunded · 已退款"]
  Refund -->|否| Alert["保留 cancelled<br/>告警并等待重试或人工核对"]
  classDef ok fill:#def6ee,stroke:#24856e,color:#104f43
  classDef warn fill:#fff2d6,stroke:#b6791a,color:#663800
  classDef err fill:#ffe9e5,stroke:#bb5447,color:#78291d
  class Paid,Closed ok
  class Reserve,Refund warn
  class Reject,Alert err
```

支付确认需要渠道交易号。Stripe 回调的金额和币种必须与订单一致。若重新扣库存失败，[退款服务](MAPstore/services/shop_order/refund_service.py)还需核实渠道的退款结果。因此，看到 `cancelled` 时要一起核对 `payment_ref` 和退款凭据。

[订单状态契约](MAPstore/contracts/order.py)还允许部分发货与部分退款。一张订单同时发生两者时，汇总状态优先展示退款进度。客服要判断某件商品是否发出、退了几件，应分别查看明细的 `shipped_qty` 和 `refunded_qty`。

### 店铺与权限

[Identity](MAPstore/identity/README.md)决定谁能代表租户操作，[Catalog](MAPstore/services/shop_catalog/sellers.py)保存店铺及其经营状态。登录后可用 `GET /v1/auth/validate` 核对身份。店铺菜单不可见时，先查账号类型，再查店铺状态。

| `account_type` | `store_access` | 操作范围 |
| --- | --- | --- |
| `platform_manager` | `false` | 平台管理和审核。管理员不能切换成某个租户的经营成员 |
| `merchant` | `true` | 申请开店，经营被授权的商家店铺 |
| `self_operated` | `true` | 经营被授权的自营店，不获得平台管理权限 |

```mermaid
flowchart TB
  subgraph Merchant["商家入驻 · Catalog 审核"]
    direction TB
    A["经营成员提交申请"] --> Apply["apply · 待审核"]
    Apply -->|approve| Open["active · 营业"]
    Apply -->|reject| Denied["rejected · 驳回"]
    Denied -->|重新申请| Apply
    Open -->|suspend| Stop["suspended · 暂停"]
    Stop -->|resume| Open
  end
  subgraph Self["平台自营 · 分两步开通"]
    direction TB
    Admin["平台管理员选择经营成员"] --> Tenant["Identity 创建自营租户<br/>并授予经营角色"]
    Tenant --> Ensure["Catalog 按租户<br/>创建或确认店铺"]
    Ensure -->|成功| Store["active · 自营店"]
    Ensure -->|中断| Retry["保留原 tenant_id"]
    Retry -->|重试第二步| Ensure
  end
  style Self fill:transparent,stroke:#548cce
  style Merchant fill:transparent,stroke:#399e89
  classDef ok fill:#def6ee,stroke:#24856e,color:#104f43
  classDef wait fill:#fff2d6,stroke:#b6791a,color:#663800
  classDef paused fill:#ffe9e5,stroke:#bb5447,color:#78291d
  class Open,Store ok
  class Apply,Retry wait
  class Stop,Denied paused
```

- **商家申请**　经营成员通过 `POST /v1/erp/shop-apply` 提交申请，[ERP](MAPstore/services/shop_erp/api.py)校验成员后交由 Catalog 保存。管理员在 `/erp/store?tab=shops` 通过 `POST /v1/platform/shops/{tenant_id}/{action}` 执行[审核操作](MAPstore/services/shop_catalog/seller_api.py)。历史状态 `approved` 也可批准或驳回。若传入的 `expected_version` 过期，服务返回 409，刷新店铺后再决定是否操作。
- **自营开店**　先调用 `POST /v1/platform/self-operated-stores` [创建租户并绑定成员](MAPstore/identity/admin_api.py)，保存返回的 `tenant_id`。再调用 `POST /v1/platform/shops/{tenant_id}/ensure-self` 确认店铺。第二步超时可以沿用同一个租户重试。自营店不走商家审核流程。
- **追溯操作**　Catalog 和 Order 将变更与审计记录一起提交。`GET /v1/platform/audit?tenant_id=...` 汇总两端记录，任一上游不可用时返回 503。账号和成员授权变更另查 `GET /v1/platform/identity-audit`。

### ERP 桌面工作台

在 `/erp/login` 使用密码或邮箱验证码登录。账号通过 Commerce 身份校验后，[导航和全局搜索](MAPstore/webfront/apps/erp/src/components/Layout.tsx)只显示当前角色可用的功能。按 `Ctrl + K` 或 `⌘ K` 搜索，方向键选择，回车打开，`Esc` 关闭。侧栏折叠状态保存在当前浏览器中。

| 要做的事 | 从哪里进入 | 注意事项 |
| --- | --- | --- |
| 处理经营待办 | [商户与自营工作台](MAPstore/webfront/apps/erp/src/pages/DashboardPage.tsx) `/erp/` | 从待发货、低库存、待上架和运输中订单进入对应工作区。销售趋势可切换近 7 日或 30 日，并展开每日金额。自营账号可从侧栏切换已获授权的商城。 |
| 维护商品和规格 | [商品中心](MAPstore/webfront/apps/erp/src/pages/ProductsPage.tsx) `/erp/stock?tab=products` | 按商品名、分类、状态、供应商和低库存筛选。商品总数覆盖全部匹配结果，SKU、上架有货和低库存数量只统计当前页。展开经营明细可查看采购、销量与补货信息。 |
| 查单与履约 | [店铺订单](MAPstore/webfront/apps/erp/src/pages/ShopOrdersPage.tsx) `/erp/orders?tab=orders` | 输入订单号或买家邮箱后按回车应用。修改关键词后，CSV 导出会暂停，直到应用或重置筛选。可逐包查看轨迹，关闭详情后焦点返回原操作。 |
| 审核和平台管理 | [平台管理工作台](MAPstore/webfront/apps/erp/src/pages/PlatformDashboard.tsx) `/erp/` | 管理商家授权、商品与内容审核、客服、支付和提现。全平台订单页只读。管理账号不能进入店铺装修或执行店铺履约。 |

**统计服务不可用时**　[经营统计](MAPstore/runtime/analytics_client.py)需要 Thor 分析服务。独立运行 Commerce 且没有配置该服务时，统计接口会返回 503。工作台保留可用的检查结果和业务入口，缺失指标显示为“—”。点击提示中的“重试”只会重新请求失败的数据源。

## 跨应用连接

一个常见需求是让 Thor 观察 ERP 已发布的退款或取消事件，再把决策结果发回 ERP。**读取信号和投递结果需要分别授权**。两个 HTTP 请求都由 Thor 发起，数据流向相反。ERP 侧分别用 `COMMERCE_SIGNAL_CONNECTORS` 和 `COMMERCE_OUTCOME_CONNECTORS` 配置授权范围。

```mermaid
sequenceDiagram
    participant T as Thor Agent
    participant R as 注册表与策略
    participant D as Thor 数据库
    participant E as Commerce ERP
    T->>R: 校验 signals.observe.v1
    R-->>T: 返回授权范围、来源和端点
    T->>D: 读取上次提交的时间与事件 ID
    T->>E: POST signals/observations/v1
    E->>E: 核对凭据、租户、环境、应用与来源
    E-->>T: 已发布事件与下一页游标
    alt 新事件或内容一致的重放
        T->>D: 去重，原子提交观察记录与游标
    else 同一事件 ID 对应不同内容
        T->>D: 回滚本页，保留原游标
    end
    Note over T,E: 决策到达结算窗口后，单独校验写权限
    T->>D: 一起提交决策结果和待投递事件
    T->>R: 校验 outcomes.deliver.v1
    alt 绑定可用
        T->>E: POST decision-settled 与幂等键
        E-->>T: 返回事件 ID，键与内容冲突时返回 409
    else 写入授权不可用
        T->>D: 记录失败并按退避策略重试
    end
```

| 联调步骤 | 检查点 |
| --- | --- |
| 1. 注册连接 | [注册表](thor/connectors/registry.py)按 `tenant_id`、`env`、`application_id` 解析绑定与访问策略。生产端点要求 HTTPS，凭据使用专用的密钥引用 |
| 2. 启动轮询 | [Agent 生命周期](thor/connectors/lifecycle.py)默认关闭 `THOR_SIGNAL_CONNECTORS_ENABLED`。启用后向 [ERP 观察接口](MAPstore/services/shop_erp/connector_api.py)发起 `POST /internal/erp/events/signals/observations/v1` |
| 3. 检查进度 | [连接器](thor/connectors/bridge.py)按 `published_at` 和事件 ID 分页。`SignalObservation` 保存事件和内容摘要，`ConnectorCheckpoint` 保存游标。缺少可用的应用绑定时，决策保持待结算，不能将缺失观测记成零 |
| 4. 检查回写 | `OUTCOME_SETTLER_ENABLED` 默认开启，控制[结果结算器](thor/intelligence/outcome/settler.py)。[ERP 接收接口](MAPstore/services/shop_erp/events_internal_api.py)处理 `POST /internal/erp/events/decision-settled`，相同键和内容重试时返回原事件 ID |

**投递失败与重试**　Thor 在同一事务写入 `DecisionOutcome` 和 `DecisionOutcomeEventOutbox`。待投递事件的 `available_at` 初始值等于本次结算时间，提交后即可领取。若 ERP 已入库但响应丢失，Thor 按退避时间重发，保留原幂等键。连续失败达到记录的 `max_attempts`（默认 12）后，状态转为 `dead`。排查时用 `decision_id` 对照 `attempts`、`available_at` 和 `sent_at`，详见[断线与重启测试](thor/tests/test_registered_signal_connector.py)。

**凭据方向**　Commerce 用 `COMMERCE_THOR_SERVICE_CREDENTIALS` 校验获准调用指定业务路由的 Thor 服务。反向调用 Thor 时，身份连接、分析查询、模型对话分别使用 `COMMERCE_THOR_CONNECTOR_TOKEN`、`COMMERCE_THOR_ANALYTICS_TOKEN`、`COMMERCE_THOR_MODEL_TOKEN`。这些路由凭据与上图的注册连接器密钥分开配置。详见 [Commerce 凭据校验](MAPstore/core/service_credentials.py)、[Thor 路由授权](thor/core/service_credentials.py)和[跨进程重试测试](tests/test_registered_signal_real_http.py)。

## 数据库迁移

[Thor 表归属](thor/core/db_bindings.py)只包含 `platform` 和 `agent_control` 两个逻辑库。当前 Compose 将它们指向同一个 PostgreSQL 数据库。[Commerce 业务表](MAPstore/core/db_bindings.py)分属四个物理库，Identity 另有自己的模型和迁移链。应用运行角色只访问所属数据库，迁移角色单独配置。

| 数据库 | 当前迁移版本 | Compose 任务 |
| --- | --- | --- |
| [Thor](thor/alembic/versions/) | `thor_0003` | `platform-db-migrate`，显式运行 |
| [Identity](MAPstore/identity/alembic/versions/) | `commerce_identity_0002` | `commerce-identity-schema-release` |
| [Catalog](MAPstore/migrations/catalog/versions/) / [Support](MAPstore/migrations/support/versions/) | `commerce_catalog_0002` / `commerce_support_0001` | `catalog-support-schema-release` |
| [Order](MAPstore/migrations/order/versions/) / [ERP](MAPstore/migrations/erp/versions/) | `commerce_order_0002` / `commerce_erp_0001` | `commerce-schema-release` |

**从历史混合库迁移时，不要直接执行空库初始化或 `alembic stamp`。** [历史迁移](integration/legacy/thor_alembic_versions/)只供追溯。先备份、隔离恢复、核对并冻结写入，再按[迁移与切流顺序](thor/docs/app-separation/2026-09-28-six-block-delivery.md#真实迁移切流顺序)逐库处理。

- [Thor](thor/scripts/adopt_database.py) 和 [Commerce](MAPstore/scripts/commerce_adopt.py) 各自通过 `inspect → verify → adopt` 核验历史版本、表结构、行级安全策略、权限及备份凭据。
- [Identity](MAPstore/identity/migrate.py) 和 [SellerShop](MAPstore/scripts/migrate_seller_shops.py) 使用显式清单执行 `inspect → copy → verify`。保留业务 ID，单独指定 Commerce 管理员，旧会话和令牌不迁移。完成两边数据核对后，才能让 `thor_0002` 归档旧店铺和租户经营类型。`thor_0003` 增加连接器游标和观察记录。

## 排查问题

在选择模式的终端中执行 `map_compose ps -a`，再用 `map_compose logs --tail=100 服务名` 查看相关进程。一次性迁移任务以退出码 0 结束属于正常情况。对外分享日志前请清除令牌、连接串和个人数据。

| 现象 | 优先检查 | 判断依据 |
| --- | --- | --- |
| 全栈登录进入了错误的应用 | Commerce 开发服务器的 `VITE_API_TARGET` | `full` 的 Commerce 入口在 8001，两个单栈模式都在 8000 |
| Commerce 网关未启动或 `/readyz` 返回 503 | `shop-identity` 的数据库、Redis、JWT、OTP、SMTP，再查 Catalog、Order、ERP 和 Support | [网关就绪检查](MAPstore/gateway/app.py)并发检查五个上游。`/healthz` 只反映进程存活 |
| Thor 就绪，但提交消息失败 | `GET /v1/applications`、租户、环境、工作区、会话与并发限制 | [平台探针](thor/governance/readiness.py)检查数据库和 Redis。漏传应用返回 400，应用不可见或会话不匹配返回 404，并发受限返回 429 |
| 有 `run_id` 但一直排队 | 先查派发记录，再查 `scheduler`、队列和 `worker` 日志 | [执行时序](#从提交消息到收到事件)区分未派发、未消费与旧代次消息。若已在等待子任务，改查[恢复流程](#agent-委派与恢复) |
| 对话正常，风控指标为空 | 从事件总线依次检查 JSON 镜像、Flink、`risk-metrics` 与 Doris 导入 | [数据链路](#从运行事件到分析指标)中的实时推送与分析入库可以独立失败 |
| Flink 作业运行中，窗口迟迟不出结果 | 检查新消息的 `ts_ms` 是否为毫秒，水位线是否越过窗口末尾 | 新作业从最新偏移量开始读。只有旧消息或没有后续事件推动水位线时，完成检查点也不能证明窗口已输出。可用[隔离测试](#flink-镜像与故障恢复)复现 |
| 订单已生成，库存或付款状态未同步 | 先按 `order_no` 查订单和支付状态，再用 `order_id` 查库存投递记录 | 预留中断查 `CheckoutSaga`，经营库存延迟查 [ERP 库存投递](#库存为何要核对两次)，取消后收款查[支付确认与退款](#取消后又收到付款怎么办) |
| 跨应用数据停在旧时间 | 核对两端授权、事件来源和最后一次提交的游标 | 先区分无新事件、无权读取和整页校验失败，再检查独立的结果投递权限 |

## 测试与发布

[镜像与 CI](#镜像与工作流回归) · [Flink 验收](#flink-镜像与故障恢复) · [应用与集成测试](#应用与集成测试) · [发布与部署](#从提交到部署)

### 镜像与工作流回归

先用标准库检查跨应用导入和构建、部署引用。两次输出的 `violation_count` 均应为 0。

```bash
python3.12 scripts/check_application_imports.py --root . --strict
python3.12 scripts/check_application_artifacts.py --root . --strict
```

以下命令在临时 Python 3.12 环境中复现 [CI 的 `artifacts` 任务](.github/workflows/ci.yml)。在仓库根目录执行，保留两套应用和静态目录。

```bash
artifact_env=$(mktemp -d)
python3.12 -m venv "$artifact_env"
"$artifact_env/bin/python" -m pip install \
  -r MAPstore/services/shop_order/requirements.txt -r thor/requirements-dev.txt \
  alembic==1.13.2 PyYAML==6.0.2 kubernetes-asyncio==30.1.0
"$artifact_env/bin/python" -m pytest -q --no-cov \
  tests/test_application_artifacts.py tests/test_application_coverage_policy.py \
  tests/test_split_image_artifacts.py tests/test_split_ci_release.py \
  tests/test_split_native_fixture_artifacts.py tests/test_six_block_fixture_config.py
```

| 检查对象 | 回归测试验证的内容 |
| --- | --- |
| [Commerce 业务镜像](MAPstore/services/Dockerfile.microservice) | [镜像测试](tests/test_split_image_artifacts.py)检查四个服务所需的源码和启动导入。构建只使用 `MAPstore/` 下的应用文件，历史工具包保留在 [integration/commerce/packs/](integration/commerce/packs/) |
| [Thor Flink 镜像](thor/flink/Dockerfile) | 构建上下文为仓库根目录。`thor/flink/configure-flink.sh` 进入 `/opt/flink/`，`risk_job.py` 与 `metrics_transform.py` 进入 `/opt/jobs/`。测试核对三个源文件和目标路径 |
| [CI 依赖](tests/test_split_ci_release.py) | [原生 PostgreSQL 测试](tests/test_split_native_fixture_artifacts.py)导入 Thor 时会加载 Kubernetes 客户端。`artifacts` 显式安装与[平台依赖](thor/requirements-platform.txt)一致的 `kubernetes-asyncio` |

上述检查可以在本地发现文件缺失和导入错误。下面的验收会实际构建镜像、提交作业和验证输出。

### Flink 镜像与故障恢复

在仓库根目录准备 Docker BuildKit、Docker Compose v2 和 Python 3.12。验证 [`risk-metric-aggregation`](thor/flink/risk_job.py) 时，可以拉取发布镜像，也可以从源码构建。两种方式都使用同一套验收脚本。

**拉取发布镜像**　访问私有包前，先用拥有读取权限的账号登录 `ghcr.io`。下方命令查看多架构索引，拉取当前平台的镜像，并为本次终端会话设置测试目标。复现指定版本时，把 `latest` 换成已发布的完整提交 SHA。

```bash
export FLINK_IMAGE=ghcr.io/qishengzhao/thor-flink:latest
docker buildx imagetools inspect "$FLINK_IMAGE"
docker pull "$FLINK_IMAGE"
```

**从源码构建**　首次构建需要获取 Flink 基础镜像、Ubuntu 系统包、PyPI 依赖和 Maven Central 的 Kafka 连接器。ARM64 会在镜像内编译 PyFlink 和 `pemja`，宿主机无需安装 JDK。

```bash
export FLINK_IMAGE=map-flink:local
docker buildx build --load -t "$FLINK_IMAGE" -f thor/flink/Dockerfile .
```

**验证所选镜像**　两条测试命令分别启动新集群。两次均须出现 `PASS`，并且 `new_checkpoint` 大于 `restored`。

```bash
flink_env=$(mktemp -d)
python3.12 -m venv "$flink_env"
"$flink_env/bin/python" -m pip install aiokafka==0.11.0 PyYAML==6.0.2

# 共享卷上的文件检查点
"$flink_env/bin/python" thor/flink/smoke_test.py

# 独立 MinIO 测试桶上的 S3 检查点
"$flink_env/bin/python" thor/flink/smoke_test.py \
  --minio-image bitnamilegacy/minio:2025.5.24-debian-12-r5
```

[验收脚本](thor/flink/smoke_test.py)从 [Thor Compose](docker-compose.thor.yml) 复用 Flink 的启动入口、内存配置和提交命令。每次运行都会创建[独立集群](thor/flink/compose.smoke.yml)，只在本机回环地址开放 Kafka 和 Flink REST，退出时清理本次容器、网络和卷。默认端口 19092 和 18081 若被占用，可设置 `SMOKE_KAFKA_PORT` 和 `SMOKE_REST_PORT`。用 `FLINK_IMAGE` 指向其他本地镜像标签。

| 验收步骤 | 通过条件 |
| --- | --- |
| 提交与消费 | Kafka 输入、输出主题各有 6 个分区。作业进入 `RUNNING` 并完成首个检查点后，脚本才发送事件 |
| 分钟边界与乱序 | 测试把事件时间设在 Kafka 写入时间之前，先发下一分钟的首条事件，再补上一分钟的最后一毫秒。两租户各两个窗口，每个窗口七项指标，逐项核对 28 个键的时间边界、JSON 结构和数值 |
| 持久化与恢复 | 检查 `_metadata` 文件或对象，重启 TaskManager。原作业须从已完成的检查点恢复并完成下一次检查点，终端才会打印 `PASS` 和恢复前后的编号 |

常规部署默认写入 `s3://thor-flink-checkpoints/checkpoints/`。确认 `minio-init` 已建桶，提交端、JobManager 和 TaskManager 的 `FLINK_CHECKPOINT_URI` 一致。[启动脚本](thor/flink/configure-flink.sh)在重启时替换自己写入的配置段，只有 S3 模式才注入访问参数。上面的 MinIO 固定版本仅用于隔离测试，常规 Compose 仍使用 `minio/minio`。

### 应用与集成测试

后端测试分环境运行。Thor 使用 [平台依赖](thor/requirements-platform.txt)、[Agent 依赖](thor/requirements.txt)和[测试依赖](thor/requirements-dev.txt)。Commerce 测试使用 [Order 依赖](MAPstore/services/shop_order/requirements.txt)、同一份测试工具清单及 CI 指定的 Alembic、数据库驱动等附加包。两套测试分别执行 [40% 源码覆盖率门槛](.coveragerc)。

| 验证范围 | 环境与入口 |
| --- | --- |
| [Thor](thor/tests/) 和 [Commerce](MAPstore/tests/) | 按 CI 的 `test` 矩阵准备 PostgreSQL 16 工具、Docker 与 `postgres:16` 镜像 |
| [六服务 HTTP 与浏览器流程](tests/test_hard_split_real_services.py)、[连接器重启与重试](tests/test_registered_signal_real_http.py) | [隔离环境](integration/six_blocks/live_fixture.py)使用 Redis、最新静态产物、Playwright 与 Chrome。设置 `SIX_BLOCK_PG_BIN` 指向 PostgreSQL 15 工具目录，或设置 `SIX_BLOCK_POSTGRES_IMAGE=postgres:16` 使用已缓存的镜像 |
| [前端开发](#前端开发)与应用边界 | 分别在两套 npm 工作区运行类型、路由、边界和构建检查。Commerce 另有下方的开发回归 |

```bash
# 在各自的测试环境中择一执行
python -m pytest thor/tests -q --cov=thor --cov-report=term-missing --cov-fail-under=40
python -m pytest MAPstore/tests -q --cov=MAPstore --cov-report=term-missing --cov-fail-under=40

# 在上表的集成测试环境执行
python -m pytest tests/test_hard_split_real_services.py tests/test_registered_signal_real_http.py -v --no-cov
```

> [!NOTE]
> [六服务测试环境](integration/six_blocks/live_fixture.py)刻意留空 SMTP 配置。此时 Identity 和网关的 `/readyz` 应返回 503，另外四个业务服务应返回 200。该测试验证依赖未就绪时的行为。本地正常启动仍需配置邮件服务。

Commerce 的开发回归覆盖页面交互、类型检查、构建和生产模拟数据检查。请保留完整仓库目录，[店面模块测试](MAPstore/webfront/apps/erp/src/storefront/storefront-module-matrix.test.cjs)会读取 [Thor 文档目录中的测试矩阵](thor/webfront/docs/storefront-module-support-matrix.json)。每次使用新的输出路径，避免覆盖既有报告。

```bash
report_dir=$(mktemp -d)
npm --prefix MAPstore/webfront run verify:development -- \
  --build-dir "$report_dir/static" --output "$report_dir/frontend.json"
```

**ERP 桌面浏览器回归**　上面的[六服务浏览器测试](integration/six_blocks/browser_check.mjs)通过真实登录和网关验证商家管理、账号隔离、侧栏、命令搜索及订单筛选。工作台和店铺订单页检查 1024、1280、1440、1920 像素四档桌面宽度。

下面两项前端专项测试使用隔离的接口样例。[商品编辑](MAPstore/webfront/scripts/verify-product-integrity.cjs)检查默认列宽、批量选择、未保存操作和键盘焦点。[工作台与大屏](MAPstore/webfront/scripts/verify-operations-screen.mjs)检查销售图表、部分失败、重试和零值显示。第二项需先启动本地 ERP 预览。已安装 Playwright Chromium 时可省略 `SCREEN_UI_CHROME`。

```bash
# 终端一，在仓库根目录构建并预览
npm --prefix MAPstore/webfront run build:erp
npm --prefix MAPstore/webfront/apps/erp run preview -- --host 127.0.0.1 --port 4181 --strictPort

# 终端二，在仓库根目录运行
node MAPstore/webfront/scripts/verify-product-integrity.cjs
SCREEN_UI_BASE=http://127.0.0.1:4181/erp \
  SCREEN_UI_CHROME="/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  node MAPstore/webfront/scripts/verify-operations-screen.mjs
```

**Shopfront 浏览器回归**　使用本机 Chrome 和独立测试网关。下面的例子假设网关位于 `127.0.0.1:8001`，使用 [Commerce 默认允许的来源](MAPstore/core/config.py) `http://127.0.0.1:5173`。请按实际测试环境调整地址。测试会在独立浏览器上下文中保存分析偏好、加入购物车，不会提交订单或付款。

```bash
# 终端一，在仓库根目录构建并预览
npm --prefix MAPstore/webfront run build:shopfront
VITE_API_TARGET=http://127.0.0.1:8001 npm --prefix MAPstore/webfront/apps/shopfront run preview -- --host 127.0.0.1 --port 5173 --strictPort

# 终端二，在仓库根目录运行
export SHOP_UI_BASE=http://127.0.0.1:5173/store/
HOME_PLAYWRIGHT_BASE="$SHOP_UI_BASE" HOME_PLAYWRIGHT_EVIDENCE="$(mktemp -d)" \
  node MAPstore/webfront/scripts/verify-homepage-real-playwright.mjs
SHOP_UI_EVIDENCE="$(mktemp -d)" node MAPstore/webfront/scripts/verify-shopfront-browse.mjs
```

[首页检查](MAPstore/webfront/scripts/verify-homepage-real-playwright.mjs)覆盖授权、搜索跳转与商品接口中断。[选购流程](MAPstore/webfront/scripts/verify-shopfront-browse.mjs)需要有商品的测试目录，至少有一个可进入的分类、12 件可按库存筛选的在售商品和一个可直接加购的商品。脚本按首页首件商品的名称搜索，检查首屏价格、筛选撤销、排序、详情返回和加购，输出截图与 `results.json`。

[购买流程](MAPstore/webfront/scripts/verify-shopfront-purchase.mjs)使用本机隔离测试目录。默认自营店需有可浏览的分类和三件可直接加购的商品。主商品为美元、有图且库存至少两件，另两件分别为欧元、美元且无图。测试目录需对美国返回完整美元报价，对德国返回不可配送。把示例标识换成测试目录中的实际值。

```bash
SHOP_UI_PRODUCT=qa-electronics \
SHOP_UI_ALT_PRODUCT=qa-eur \
SHOP_UI_PLATFORM_PRODUCT=qa-second \
SHOP_UI_EVIDENCE="$(mktemp -d)" node MAPstore/webfront/scripts/verify-shopfront-purchase.mjs
```

[多语言回归](MAPstore/webfront/scripts/verify-shopfront-languages.mjs)沿用上述默认自营店、美元商品和美国报价。浏览器固定为英语，测试过程中在站内切换语言。另开一个繁体中文浏览器环境，检查首次识别、词典下载延迟和刷新后的语言选择。

```bash
# 仓库根目录。词典、插值变量、语言匹配、格式和自营店组件测试也在 Frontend CI 中执行
node --experimental-strip-types --test MAPstore/webfront/apps/shopfront/src/i18n/*.test.mjs
node MAPstore/webfront/scripts/verify-buyer-support.cjs

# 需要上文的本机 Chrome、网关和 Shopfront 预览
SHOP_UI_PRODUCT=qa-electronics \
SHOP_UI_EVIDENCE="$(mktemp -d)" node --experimental-strip-types MAPstore/webfront/scripts/verify-shopfront-languages.mjs
```

可选参数 `SHOP_UI_ARTICLE` 指定本店已发布且关联在售商品的文章标识。

[单店隔离回归](MAPstore/webfront/scripts/verify-shopfront-single-store.mjs)需要在隔离目录中另外准备一家店。它与默认店各有一件网址标识（`slug`）相同、ID 和中文名称不同的商品。脚本读取两店接口作为对照，验证旧分店链接、外店关键词、混合购物车和收藏、切换语言及结账。若默认店已发布 `platform` 装修页，可加 `SHOP_UI_PUBLISHED=1` 检查商品网格、指向 `/shop` 和主商品详情的链接。

```bash
# 沿用上文的 SHOP_UI_BASE 和本地隔离目录
SHOP_UI_OTHER_SELLER=self-02 SHOP_UI_PRODUCT=qa-electronics \
SHOP_UI_EVIDENCE="$(mktemp -d)" node MAPstore/webfront/scripts/verify-shopfront-single-store.mjs

# 在已安装 Commerce 测试依赖的仓库根目录运行
python -m pytest -q --no-cov MAPstore/tests/test_shop_scope.py MAPstore/tests/test_shop_directory_preview.py \
  MAPstore/tests/test_public_product_resolution.py MAPstore/tests/test_shop_wishlist.py MAPstore/tests/test_catalog_single_shop.py
```

[第三阶段回归](MAPstore/webfront/scripts/verify-shopfront-phase-three.mjs)使用基础首页和本店两件不同在售商品。第一件须能按名称搜索、直接加购并获得美国配送报价，首页货架还需有同币种、同分类或同部门的其他有货商品。脚本用临时访客记录检查批量查询、推荐、清除记录、键盘焦点、商品结构化数据、授权与撤回。它会写入测试统计事件，请使用独立测试库。

```bash
SHOP_UI_PRODUCT=qa-electronics SHOP_UI_RECENT=qa-mobile-phones-accessories \
SHOP_UI_EVIDENCE="$(mktemp -d)" node MAPstore/webfront/scripts/verify-shopfront-phase-three.mjs

python -m pytest -q --no-cov MAPstore/tests/test_storefront_seo.py MAPstore/tests/test_shopfront_conversion.py
```

[Frontend CI](.github/workflows/webfront.yml)随前端改动运行单店、推荐、分析授权、键盘操作、筛选、购物车和 SEO 测试。浏览器实测与数据库报表另在本地隔离环境执行。

| 本地回归项目 | 测试条件和已验证结果 |
| --- | --- |
| 页面和服务 | PostgreSQL 15、Redis、Commerce 六服务和 Shopfront 正式构建。前端开发回归 83 组、边界测试 20 项通过。Commerce 全量回归通过 1,207 项，覆盖率 42.02%，达到 40% 门槛。补充目录租户绑定用例后，单独复跑 8 项服务端 SEO 测试全部通过。 |
| 单店隔离 | 1440 × 920 和 390 × 844 下均验证了旧链接跳转、同名商品、旧收藏迁移、购物车和按币种结账。另通过隔离网关核对两个账号的收藏归属，并检查默认店发布装修后的首页与商品链接。 |
| 回访推荐和性能 | 同一批 8 条浏览记录在 1440 和 390 像素宽的 Chrome 视口中均从 8 次商品详情请求降到 1 次批量请求。两端均验证了清除记录后推荐消失、每次只加载一份首图。这组结果仅衡量请求数。 |
| 焦点与收录 | 两端实测跳至主内容、分类导航、购物车键盘操作、搜索和结账页不收录、商品报价与结构化数据一致。通过隔离网关检查普通浏览器、Googlebot 和 Twitterbot 的首页与商品页，混合访问后仍能读取本店站点地图，重复 `shop` 参数不能引入外店商品。 |
| 转化分析 | 用临时授权的桌面和手机各完成一条选购流程，在 Order 只读报表核对搜索点击、详情加购、购物车进入结账的分子和分母。撤回后不再上报，未测试的平板组比率为 `null`。测试数据不能反映真实业务转化率。 |
| 词典与组件 | 22 份词典各 717 个词条，键名与插值变量检查通过。保留的 21 套品牌组件分别用 22 种语言测试，不会创建买家店铺入口。客服对话切换语言后保留草稿及失败重试状态。 |
| 站内切换 | 1440 × 900 和 390 × 900 共 44 次商品页切换、8 次结账切换、6 次文章关联商品检查通过。验证接口语言、商品名、地区名称、金额、从右向左布局、邮箱、结账分组和店铺分类。另以 `zh-HK` 启动并延迟法语词典下载，检查后选的简中仍然生效。 |
| 浏览与返回 | 1440 × 920 简中，390 × 844 简中、英文和阿拉伯语。筛选、排序、返回定位及加购通过。处理分析偏好后，手机首页首件商品距顶部约 405 像素，搜索结果约 239–250 像素。 |
| 购买与结账 | 1440 × 920 简中和英文，390 × 844 简中、英文和阿拉伯语，320 × 720 德语。六组 Chrome 测试均通过。390 像素宽的商品列表首件商品距顶部约 239 像素，结账摘要下沿约 193 像素。数值随文案、目录和屏幕变化。 |
| 异常与隔离 | 两件美元商品合并，欧元商品独立结账。主动中断一次报价请求，验证旧费用消失、重试恢复、不可配送时阻止下单。另检查客服与购买按钮无遮挡、返回购物车后缓存图片可见。 |

浏览器检查使用桌面和移动视口，移动视口启用触控模拟。上述结果不包含实体手机、生产部署、真实订单或支付验证。

<details>
<summary>本地与 GitHub Actions 验证记录 · 2026-12-17</summary>

- **源码与构建**　两项严格边界检查均为 0 违规。Python 3.12 按 `artifacts` 依赖运行 78 项测试，全部通过，包含新增的双架构测试与发布顺序检查。
- **服务与数据库**　Python 3.11 隔离环境运行根目录 `tests/`，112 项通过，其中包含前述构建检查。六服务联调用本地 PostgreSQL 15、Redis 和 Chrome。另用 PostgreSQL 16 容器验证了 Agent 完成、超时和取消的并发处理。
- **专项回归**　Thor 连接器与结果结算 80 项、Commerce 店铺、网关、订单管理与连接器 197 项通过。重启测试覆盖 ERP 已接收事件但响应丢失时的幂等重试。
- **前端**　两个工作区均通过类型、路由、边界和构建检查。Commerce 开发回归 68 组通过。
- **Flink 镜像**　三套 Compose 配置均解析通过。在 `linux/arm64` 完整构建了 Flink 1.18.1、[PyFlink 1.18.1](thor/requirements-flink.txt)、Java 11 和 Python 3.10 镜像。构建使用校验过的 Ubuntu 和 PyPI 缓存，Kafka 连接器通过 SHA-256 校验，S3 插件取自基础镜像。`pip check` 和 16 项指标与导入配置测试通过。
- **Flink 双架构**　GitHub Actions 原生构建 `linux/amd64` 和 `linux/arm64`，每种架构分别搭配 Kafka 3.9.1 验证本地卷和 MinIO。四轮均核对 28 项指标和检查点元数据，重启 TaskManager 后均从第 2 个检查点恢复并完成第 3 个。未验证 Doris 实库或生产交易。

</details>

### 从提交到部署

[CI/CD 工作流](.github/workflows/ci.yml)在面向 `main` 的拉取请求以及推送到 `main`、`codex/**` 时触发。下图把并行检查按依赖关系分组。任何必需检查失败都会阻止发布。

```mermaid
flowchart TB
  In["推送或拉取请求"] --> A["源码与构建边界<br/>artifacts"]
  In --> F["两套前端<br/>检查与构建"]
  In --> T["两套后端覆盖率<br/>引擎约束 · PostgreSQL 隔离"]
  A --> I["9 个应用镜像<br/>导入与命令行检查"]
  F --> I
  F --> H["真实 HTTP<br/>与浏览器测试"]
  In --> X["Flink 原生构建<br/>AMD64 和 ARM64"]
  X --> S["每种架构验证 Kafka 窗口<br/>本地卷与 MinIO 恢复"]
  S --> G
  T --> G{"全部通过且为<br/>main 推送？"}
  I --> G
  H --> G
  G -->|否| End["停止发布"]
  G -->|是| P["发布 9 个应用镜像"]
  G -->|是| M["核对两份 Flink 归档<br/>发布并校验多架构索引"]
  P --> D{"两组发布均成功<br/>且获得部署授权？"}
  M --> D
  D -->|否| Hold["保留镜像"]
  D -->|是| Thor["thor · 数据库已预迁移"]
  D -->|是| Shop["shop · 等待三个迁移任务"]
  Thor --> Check["滚动更新与就绪探测<br/>Thor 另核对迁移版本"]
  Shop --> Check
  classDef ci fill:#e7f1ff,stroke:#3671b9,color:#123862
  classDef ok fill:#def6ee,stroke:#24856e,color:#104f43
  classDef gate fill:#fff2d6,stroke:#b6791a,color:#663800
  class A,F,T,I,H,X,S ci
  class G,D gate
  class P,M,Check ok
```

- **构建与发布**　9 个应用镜像包含 Thor 平台与 Agent、Commerce 网关与 Identity、四个业务服务以及 Catalog/Support 迁移镜像。Flink 有独立的双架构测试矩阵。两组发布任务共用全部检查，直接加载已测试的镜像归档。部署清单按提交 SHA 固定版本。
- **Flink 验收**　`ubuntu-24.04` 和 `ubuntu-24.04-arm` 分别原生构建 `linux/amd64` 和 `linux/arm64`。每个运行器先核对镜像架构、Python 依赖和非 root 写权限，再依次运行[两套故障恢复测试](#flink-镜像与故障恢复)。任一架构失败都会阻止发布。
- **Flink 标签**　`publish-flink` 在推送前检查两份归档的 SHA-256、架构和提交标签。它将两个平台的清单按摘要合并到 `ghcr.io/qishengzhao/thor-flink:<完整提交 SHA>`，核验平台与摘要后再更新 `latest`，并比对两个索引。拉取时 Docker 根据主机架构选择对应镜像。这个流程只发布 Flink 镜像，不会新增 Kubernetes 工作负载。
- **部署前提**　需要 `DEPLOY_K8S=true`、`production` 环境授权和集群凭据。[Thor 清单](thor/deploy/k8s.yaml)使用 `thor` 命名空间，需预先迁移数据库。工作流在滚动更新后检查数据库版本与 Alembic head 是否相同。
- **Commerce 切流**　[Commerce 清单](MAPstore/deploy/k8s-shop.yaml)使用 `shop` 命名空间。先准备[数据库](MAPstore/deploy/k8s-shop-databases.yaml)和服务 Secret，等待三个迁移 Job 完成。Ingress 将部分路径直接转发给业务服务，其余请求由 `shop/api:80` 转给网关。确认公网拒绝 `/internal` 及其子路径。
- **业务验收**　[Commerce 发布检查](MAPstore/scripts/shop_release_gate.sh)需要目标地址、支付、邮件、物流配置及真实交付证据。镜像发布和 `/readyz` 成功都不能证明真实付款、退款或履约已完成。

## 维护与历史

- [仓库规则](AGENTS.md)要求代码、测试、配置、迁移或部署变更同步更新根 README。新测试按应用放置，跨应用契约放在根目录 `tests/`。旧混合测试在 [integration/legacy/](integration/legacy/)，[历史 Commerce 工具包](integration/commerce/packs/)不会自动装入 Thor。
- [Thor 说明](thor/README.md) · [Commerce 说明](MAPstore/README.md) · [拆分设计](thor/docs/app-separation/2026-09-23-thor-commerce-hard-split-design.md) · [Agent 与工作流路线图](thor/docs/system-rsi/README.md)。设计文档包含规划中的功能。
- [2026-09-28 交付记录](thor/docs/app-separation/2026-09-28-six-block-delivery.md)保留当时的测试结果、镜像构建阻碍和生产切流条件。[旧版 README](https://github.com/QiShengZhao/MAP/blob/ac340e977f65e3d1abac7583aea7af9b4264ac1e/README.md)保留完整阶段日志。当前生产状态需通过目标环境的发布和验收记录确认。
