# MAP

MAP 在同一个仓库中维护两个可以分别部署的应用。**Thor** 为租户提供数据治理、分析与 AI Agent 执行环境。**Commerce**（目录名 `MAPstore`）面向多商户跨境零售，包含买家商城、商家 ERP 和电商平台管理。两者分别管理用户身份、数据库、迁移和前端构建。需要联动时，通过单独授权的 HTTP 接口交换数据。

[本地开发](#本地开发) · [启动服务](#启动服务) · [请求与数据流](#请求与数据流) · [数据库迁移](#数据库迁移) · [测试与发布](#测试与发布)

| 我要做什么 | 入口 | 从哪里读代码 |
| --- | --- | --- |
| 发起对话、查看执行过程 | Thor Client `/desktop/` | [客户端](thor/webfront/apps/client/) · [Run API](thor/api/routes_run.py) · [执行器](thor/execution/) |
| 管理平台用户、计费配额、日志和审计 | Thor Console `/admin/` | [控制台导航](thor/webfront/apps/console/src/navigation.tsx) · [平台路由](thor/platform/api/) |
| 查询指标、血缘、质量与报表 | Thor 平台 API `/v1/metrics`、`/v1/data-catalog/*` 等 | [数据服务](thor/data/analytics/) · [分析仓库](thor/analytics/) |
| 搜索商品、比较报价、结算和查单 | Shopfront `/store/`，支持桌面和移动浏览器 | [商城](MAPstore/webfront/apps/shopfront/) · [Catalog](MAPstore/services/shop_catalog/) · [Order](MAPstore/services/shop_order/) |
| 经营店铺、管理库存、采购和履约 | ERP `/erp/`，仅支持桌面浏览器 | [商家后台](MAPstore/webfront/apps/erp/) · [ERP 服务](MAPstore/services/shop_erp/) · [客服](MAPstore/services/shop_support/) |
| 审核店铺、管理用户、支付渠道和提现 | Commerce 管理账号登录 `/erp/store?tab=shops` 等管理页 | [网关分发](MAPstore/gateway/app.py) · [身份与权限](MAPstore/identity/README.md) · [店铺审核](MAPstore/services/shop_catalog/seller_api.py) |

ERP 编辑器里的移动预览展示买家商城。Commerce 管理账号和店铺经营账号分开授权。Thor Console 只管理 Thor 自身资源。仓库中的 [Agent Console 原型](thor/webfront/apps/agent-console/) 尚未挂载为独立产品入口。

## 本地开发

以下命令在仓库根目录用 Bash 执行。后端和 CI 使用 **Python 3.12**，两套前端可统一使用 **Node.js 22.12+** 和 npm。下面的容器启动流程使用 Docker Compose 插件，单独检查代码或构建页面无需启动容器。

### 先验证源码与前端

下面两个脚本只用 Python 标准库，分别检查跨应用导入和跨应用构建、部署引用。输出中 `violation_count` 为 0 表示没有命中相应规则。镜像所需文件是否齐全还要单独检查。

```bash
python3.12 scripts/check_application_imports.py --root . --strict
python3.12 scripts/check_application_artifacts.py --root . --strict
```

每套前端都有自己的锁文件和 `packages/shared`。用 `frontend` 选择工作区，保持当前目录为仓库根目录。构建全栈镜像前，两套都要构建一次。

```bash
frontend=thor/webfront   # Commerce 改为 MAPstore/webfront
npm --prefix "$frontend" ci --ignore-scripts
npm --prefix "$frontend" run typecheck
npm --prefix "$frontend" run route-smoke
npm --prefix "$frontend" run test:boundary
npm --prefix "$frontend" run build
```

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

## 启动服务

> [!WARNING]
> 当前版本有两处缺失的 Docker 构建输入。三套 Compose 文件可以做配置检查，但完整的 `up --build` 会受影响。
>
> - **Commerce 和全栈**　[业务服务 Dockerfile](MAPstore/services/Dockerfile.microservice) 的公共阶段两次复制 `MAPstore/packs`，当前仓库没有该目录。Catalog、Order、Support、ERP 及依赖 Order 镜像的迁移任务都会受影响。
> - **Thor 和全栈**　[Flink Dockerfile](thor/flink/Dockerfile) 仍从 `backend/flink/` 复制脚本，文件实际在 [thor/flink/](thor/flink/)。

### 选择一种组合

| 模式 | Compose 文件 | 配置模板 | 宿主机入口 |
| --- | --- | --- | --- |
| `thor` | [docker-compose.thor.yml](docker-compose.thor.yml) | [thor/.env.example](thor/.env.example) | `127.0.0.1:8000` → Thor `api`，根路径转到 `/site/` |
| `shop` | [docker-compose.shop.yml](docker-compose.shop.yml) | [MAPstore/.env.example](MAPstore/.env.example) | `127.0.0.1:8000` → Commerce 网关 `api`，根路径转到 `/store/` |
| `full` | [docker-compose.yml](docker-compose.yml) | [.env.example](.env.example) 和 Thor 模板 | Thor `api` 在 `8000`，Commerce `shop-gateway` 在 `8001` |

三个组合会占用部分相同的宿主机端口，联调请直接选 `full`。Commerce 单独启动自带 Identity、独立 Redis 和五个 PostgreSQL 库，无需预先启动 Thor、Agent Worker 或 Doris。

以下示例用于**新建本地开发环境**。选择模式后在同一个终端继续。示例用独立项目名隔离各模式的数据卷，已有环境请沿用原项目名和配置。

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

### 填写配置

编辑刚创建的 `.env.thor.local`、`.env.shop.local` 或 `.env.full.local`。`--env-file` 为 Compose 变量提供值，`THOR_ENV_FILE` 指向 Thor 容器实际加载的运行配置。上面的命令将默认的 `thor/.env` 路径改为仓库根目录的 `.env.thor.local`。

全栈模式需要同时填写 `.env.full.local` 和 `.env.thor.local`。两份文件中的 Thor `DATABASE_URL` 和 `JWT_SECRET` 应保持一致。根模板有两行 `COMMERCE_OTP_PEPPER`，请在本地副本中只保留一行有效值，避免后面的空值覆盖配置。不要把全栈配置文件直接注入任一应用。

| 范围 | 启动前要检查的内容 |
| --- | --- |
| Thor | 配置运行角色的 `DATABASE_URL`、`REDIS_URL`、`JWT_SECRET`、`INTERNAL_TOKEN` 和 `S3_*`。本地默认 `THOR_AGENT_ENV=sim`，生产要求 `prod`。对话还需要当前租户和环境下已激活的应用以及可用的模型渠道。 |
| Commerce 身份 | 设置独立的 `COMMERCE_JWT_KEYS`（JSON 对象，键为密钥 ID，每个密钥至少 32 字节）、`COMMERCE_JWT_ACTIVE_KID`、`COMMERCE_INTERNAL_TOKEN` 和至少 32 字节的 `COMMERCE_OTP_PEPPER`。填入核对过的 `COMMERCE_PLATFORM_TENANT_ID`，该变量本身不会创建租户。 |
| Commerce 邮件 | 配置 `COMMERCE_SMTP_HOST`、端口 465 或 587、发件地址和所需的成对账号密码。Identity 就绪检查要求有效的 SMTP 配置，生产 Order 还检查 `COMMERCE_PLATFORM_ADMIN_EMAILS`。 |
| Commerce 数据库 | 设置 `COMMERCE_IDENTITY_DB_ADMIN_PASSWORD`，替换 Catalog、Order、Support、ERP 的示例管理员密码。核对五组 `*_DATABASE_ADMIN_URL` 与 `*_DATABASE_URL`，分别供迁移和运行使用。容器内用数据库服务名和端口 `5432`。 |
| Commerce 存储与售后 | 设置 `COMMERCE_S3_ENDPOINT`、`COMMERCE_S3_ACCESS_KEY`、`COMMERCE_S3_SECRET_KEY` 和 `COMMERCE_S3_BUCKET`。单独设置至少 32 字节的 `COMMERCE_AFTER_SALES_HMAC_KEY`，`COMMERCE_AFTER_SALES_REPLAY_REDIS_URL` 必须与身份 Redis 隔离。 |

模板包含空值和开发占位符。仓库忽略 `.env.*.local`，不要把实际凭据写入模板、提交记录或诊断输出。支付、提现、物流和跨应用连接各自需要额外配置。

### 初始化与检查

先检查配置。缺少必填变量时 Compose 会指出变量名，`--quiet` 可以避免打印展开后的配置。

```bash
map_compose config --quiet
```

**使用 `thor` 或 `full` 时，先迁移 Thor 数据库。** 普通 `up` 不会运行 `platform-tools` 下的迁移任务。对新空库，将有建表权限的连接串放入当前 shell 的临时变量 `THOR_MIGRATION_URL`，只传给这次迁移。使用内置 PostgreSQL 时，按 [Compose 数据库配置](docker-compose.thor.yml)填写 `postgresql+asyncpg://agent_admin:<密码>@postgres:5432/agent_platform`。已有历史库先看[数据库迁移](#数据库迁移)。

```bash
map_compose --profile platform-tools run --rm --build \
  -e DATABASE_URL="${THOR_MIGRATION_URL:?请先设置 Thor 迁移连接串}" platform-db-migrate
```

只调试部分服务时，下面的命令会按照已选模式启动 Thor 核心进程或 Commerce 身份服务，避开缺失的镜像构建输入。它们不包含完整交易或分析链路。

```bash
if [ "$map_mode" != shop ]; then
  map_compose up -d --build api agent worker scheduler
fi
if [ "$map_mode" != thor ]; then
  map_compose up -d --build shop-identity
fi
map_compose ps -a
```

**修复对应的构建输入后**，用下面的命令启动所选组合。Commerce 的三项迁移任务由 Compose 自动安排，业务服务等待对应任务成功，网关再等待五个上游就绪。等 `ps` 显示入口健康后再请求就绪探针。

```bash
map_compose up -d --build
map_compose ps -a
curl -fsS http://127.0.0.1:8000/readyz
# 仅 full 模式还需检查 Commerce
if [ "$map_mode" = full ]; then
  curl -fsS http://127.0.0.1:8001/readyz
fi
```

| 现象 | 检查方法 |
| --- | --- |
| 服务没有启动 | 用 `map_compose ps -a` 区分一次性任务的正常退出和失败，再用 `map_compose logs --tail=100 服务名` 查失败的任务。 |
| 网关未启动或 `/readyz` 返回 503 | 先看 `shop-identity` 的数据库、Redis、JWT、OTP 和 SMTP 配置，再检查四个业务服务。[网关](MAPstore/gateway/app.py)会并发探测五个上游的 `/readyz`。 |
| Thor 就绪但对话无法运行 | [平台就绪探针](thor/governance/readiness.py)检查数据库和 Redis。再查 `/v1/applications`、模型渠道、`worker` 和 `scheduler` 日志。 |
| 更换模式 | 在原终端执行 `map_compose down`，保留数据卷，然后重新选择模式。 |

## 请求与数据流

```mermaid
flowchart TB
  subgraph T["Thor"]
    UI["Client / Console"] --> API["Platform API"]
    API --> DB[("PostgreSQL · Run / Invocation / Outbox")]
    DB --> Relay["派发与恢复"]
    Relay --> Queue["Redis Streams"]
    Queue --> Worker["Worker · Agent / Workflow"]
    Worker --> DB
    API --> Data["指标、数据质量与报表"]
    Data --> Doris[("Doris")]
    Agent["Agent 服务 · 注册连接器"]
  end
  subgraph C["Commerce"]
    Web["Shopfront / ERP"] --> GW["Commerce 网关"]
    GW --> Identity["Identity"]
    GW --> Catalog["Catalog"]
    GW --> Order["Order"]
    GW --> Support["Support"]
    GW --> ERP["ERP"]
    Order -->|库存变动 outbox| ERP
  end
  Agent -.->|按注册授权读取 Signals、投递 Outcome| ERP
```

图中展示本地请求的主要路径。Commerce 的 Identity 和四个业务服务各自持有数据库。网关负责分发请求，跨服务操作通过已认证的 HTTP RPC 或事务内记录的待投递消息（outbox）完成。

### Thor 对话与执行

1. **选择应用。** 登录后调用 `GET /v1/applications`，只会列出当前租户和 `THOR_AGENT_ENV` 下启用的应用。调用 `POST /v1/messages` 时传入 `application_id`、`workspace_id` 和 `content`。复用 `session_id` 时，用户、工作区和应用都要匹配。
2. **创建执行。** [HTTP 消息](thor/api/routes_run.py)和 [WebSocket](thor/platform/api/routes_ws.py) 的 `/v1/ws` → `message.create` 共用[创建逻辑](thor/execution/run_creation.py)。消息、Run、调用记录和派发意图在同一事务提交。HTTP 响应中的 `run_id` 用于跟踪执行。
3. **派发与恢复。** [派发器](thor/execution/dispatch_outbox.py)将任务送到 Redis Stream `agent:run:queue`。[Worker](thor/execution/worker.py) 交给 [Runner](thor/execution/runner.py) 或 [Workflow 引擎](thor/execution/workflow.py)执行。[调度器](thor/scheduling/dispatch_outbox_job.py)定期恢复等待任务、补发到期消息。
4. **查看结果。** `GET /v1/runs/{run_id}/stream` 通过 [SSE](thor/api/routes_stream.py) 先回放历史事件，再订阅实时事件，断线后可带 `Last-Event-ID` 续读。查询状态用 `GET /v1/runs/{run_id}`，取消用 `POST /v1/runs/{run_id}/cancel`。

[Agent 委派](thor/execution/delegation.py)中，`ask_agent_*` 创建独立子 Run，父 Run 保存等待记录，收到结果后从原工具调用处恢复。`transfer_to_*` 在同一个 Run 内移交控制权。工作流按依赖执行节点，可保存[检查点](thor/runtime/state.py)，并通过[等待记录](thor/execution/waits.py)跟踪子工作流。

修改执行策略时，从[引擎契约](thor/engine/contracts.py)和[执行循环](thor/engine/loop/)入手。模型路由、预算、审批、MCP 客户端和沙箱适配在 [llm_runtime](thor/llm_runtime/)。[记忆服务](thor/memory/service.py)按用户、工作区、会话或 Run 管理条目。评测、实验、偏好和训练相关代码在 [intelligence](thor/intelligence/)。

[Platform API](thor/platform/main.py) 直接挂载对话、工作流和数据路由。[Agent 服务](thor/main.py)还挂载控制面和内部接口，负责启动注册连接器。Compose 的 `agent` 没有独立映射到宿主机端口。执行任务的进程是 `worker`。

### Thor 数据中台

| 任务 | 代码与接口 |
| --- | --- |
| 追踪事件 | [事件总线](thor/data/eventbus/)支持 Redis 和 Kafka。使用 Kafka 时，`event-relay` 将运行事件转入 Redis，`audit-writer` 和 `risk-consumer` 分别消费审计与风控事件。 |
| 查找指标和数据资产 | [指标注册表](thor/platform/api/routes_metrics.py)提供 `/v1/metrics`。[Data API](thor/data/analytics/data_api.py) 在租户与环境上下文中查询指标。[数据目录](thor/platform/api/routes_data_platform.py)提供 `/v1/data-catalog/assets` 和资产血缘。 |
| 检查质量与订阅报表 | `/v1/data-quality/rules`、`/v1/data-quality/results` 和 `/v1/data/reports/subscriptions` 由 Thor 提供。`report_subscriptions` 归 Thor 平台库。 |
| 排查分析数据 | [Doris DDL](thor/analytics/ddl/) 定义 `thor_analytics`，[摄取任务](thor/analytics/ingest/)处理批同步和事件导入。[Flink 作业](thor/flink/risk_job.py)聚合实时风控指标。 |

**分析数据需要单独核实来源。** [PostgreSQL 批同步脚本](thor/analytics/ingest/pg_sync.py)仍含对 `orders`、`order_items` 等旧业务表的查询。Thor 的新库迁移链不创建这些表。接入商城报表时，要核实数据来源、同步日志和 `analytics_pg_sync` 心跳。

### Commerce 交易与经营

| 服务 | 数据归属与典型请求 |
| --- | --- |
| [Identity](MAPstore/identity/app.py) | 账号、租户、成员、会话和平台管理授权。经 `/v1/auth/*` 登录，使用 Commerce JWT，并核对撤销、禁用和成员状态。 |
| [Catalog](MAPstore/services/shop_catalog/main.py) | 商品、分类、评价、商家店铺、店面内容与报价列表。买家从 `/v1/shop/products` 浏览商品，通过 `/v1/shop/marketplace/product-offers/{product_id}` 比较报价。 |
| [Order](MAPstore/services/shop_order/api.py) | 结算报价、订单、支付、退款、退货、发货与提现。负责 `/v1/shop/quote` 和 `/v1/shop/orders`。 |
| [ERP](MAPstore/services/shop_erp/main.py) | 库存、采购、客户、承运商和履约。处理 `/v1/merchant/*` 和大部分 `/v1/erp/*`。店面、商品模型、UGC 与内容治理由网关分发给 Catalog。 |
| [Support](MAPstore/services/shop_support/main.py) | 买家联系与客服工作台，处理 `/v1/shop/contact` 和 `/v1/support/*`。 |

**结算。** Shopfront 先请求 `GET /v1/shop/quote`，再把服务端的 `quote_id` 和完整 `quote_snapshot` 原样交给 `POST /v1/shop/orders`。Order 核对店铺、目的地、币种、价格、配送与费用。报价失效返回 `409 quote_stale`，需重新报价。税费、关税或清关费用未确认时返回 `422 fee_quote_incomplete`。订单引起的 ERP 库存变动通过 [Order 库存 outbox](MAPstore/services/shop_order/erp_stock_outbox.py)投递。

**商家与自营店。** 商家通过 `POST /v1/erp/shop-apply` 申请，管理人员在 `/v1/platform/shops` 下审核、暂停或恢复。Catalog 保存 `SellerShop` 和追加式变更记录。新增自营店分两步，先由 Identity 创建租户并授权专门的经营成员，再由 Catalog 创建店铺。第二步失败时可以对同一租户重试，详见[实服务测试](tests/test_hard_split_real_services.py)。

**审计。** Catalog 和 Order 将管理操作和审计记录一起提交。管理账号通过 `GET /v1/platform/audit?tenant_id=...` 汇总这两个服务的记录。上游不可用时网关返回 503。账号与授权变更另查 `GET /v1/platform/identity-audit`。

### 跨应用连接

- Thor 和 Commerce 各有内部凭据。跨应用调用按服务身份、路由和权限范围单独授权。Commerce 调用 Thor 时，Agent 身份校验、分析查询、模型对话分别使用 `COMMERCE_THOR_CONNECTOR_TOKEN`、`COMMERCE_THOR_ANALYTICS_TOKEN`、`COMMERCE_THOR_MODEL_TOKEN`。授权规则见 [Commerce 服务凭据](MAPstore/core/service_credentials.py)和 [Thor 路由白名单](thor/core/service_credentials.py)。
- [Signals 轮询](thor/connectors/lifecycle.py)默认关闭。启用 `THOR_SIGNAL_CONNECTORS_ENABLED` 之前，需注册租户、环境、应用、有效绑定和策略，并为 ERP 配置授权与事件来源。[连接器](thor/connectors/bridge.py)从 [ERP 观察接口](MAPstore/services/shop_erp/connector_api.py)读取已发布事件，将游标和去重记录保存到 Thor 数据库。
- Outcome 使用独立授权。[ERP 接收接口](MAPstore/services/shop_erp/events_internal_api.py)对相同幂等键和内容允许重试，同一键对应不同结果时返回 409。缺少可用绑定时，[结算器](thor/intelligence/outcome/settler.py)保留待结算状态。两套服务同时启动不会自动授予这些权限。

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

## 测试与发布

### 如何选择测试

| 变更范围 | 验证入口 | 需要的环境 |
| --- | --- | --- |
| Python 导入、镜像、路由与 CI 配置 | [根目录测试](tests/)中的 `test_application_*`、`test_split_*` 和跨应用契约 | 依赖组合见 [CI](.github/workflows/ci.yml) 的 `artifacts`、`engine-purity` 任务。运行前端路由测试前先安装 Commerce 前端依赖 |
| Thor 或 Commerce 后端 | [thor/tests/](thor/tests/) 和 [MAPstore/tests/](MAPstore/tests/) | 分别使用 CI 的 `test` 矩阵安装依赖。完整测试还需要 PostgreSQL 16 工具、Docker 和 `postgres:16` 镜像 |
| Commerce 六服务与跨应用连接 | [身份、店铺、管理和浏览器](tests/test_hard_split_real_services.py) · [Signals 与 Outcome 重启重试](tests/test_registered_signal_real_http.py) | [隔离测试环境](integration/six_blocks/live_fixture.py)、Redis、当前静态产物、Playwright 与 Chrome。用 `SIX_BLOCK_PG_BIN` 指定 PostgreSQL 工具目录，或通过 `SIX_BLOCK_POSTGRES_IMAGE=postgres:16` 选择已缓存的镜像 |

后端测试分环境运行。Thor 使用 [平台依赖](thor/requirements-platform.txt)、[Agent 依赖](thor/requirements.txt)和[测试依赖](thor/requirements-dev.txt)。Commerce 测试使用 [Order 依赖](MAPstore/services/shop_order/requirements.txt)、同一份测试工具清单及 CI 指定的 Alembic、数据库驱动等附加包。两套测试分别执行 [40% 源码覆盖率门槛](.coveragerc)。

排查构建问题时请区分两类失败。[镜像文件检查](tests/test_split_image_artifacts.py)会在解析 Dockerfile 时报告缺少 `MAPstore/packs`。[本地 PostgreSQL 测试配置检查](tests/test_split_native_fixture_artifacts.py)还会导入 Thor 包，单用当前 CI 的 `artifacts` 依赖会缺少 `kubernetes_asyncio`，这组测试可在完整 Thor 环境中复查。

```bash
# 在各自的测试环境中择一执行
python -m pytest thor/tests -q --cov=thor --cov-report=term-missing --cov-fail-under=40
python -m pytest MAPstore/tests -q --cov=MAPstore --cov-report=term-missing --cov-fail-under=40

# 在上表的集成测试环境执行
python -m pytest tests/test_hard_split_real_services.py tests/test_registered_signal_real_http.py -v --no-cov
```

Commerce 还有一套前端开发回归，覆盖页面交互、类型检查、构建和生产模拟数据检查。请保留完整仓库目录，[店面模块测试](MAPstore/webfront/apps/erp/src/storefront/storefront-module-matrix.test.cjs)会读取 [Thor 文档目录中的测试矩阵](thor/webfront/docs/storefront-module-support-matrix.json)。每次使用新的输出路径，避免覆盖既有报告。

```bash
report_dir=$(mktemp -d)
npm --prefix MAPstore/webfront run verify:development -- \
  --build-dir "$report_dir/static" --output "$report_dir/frontend.json"
```

### 发布边界

[主工作流](.github/workflows/ci.yml)检查源码与构建边界、引擎约束、后端覆盖率、真实 PostgreSQL 租户隔离、前端和六服务集成。镜像使用刚构建的静态文件，在容器内验证导入和运维命令。推送到 `main` 且前置检查通过后，发布已测试的镜像到 GHCR。部署还要求 `DEPLOY_K8S=true`、`production` 环境授权和集群配置。

- [Thor 清单](thor/deploy/k8s.yaml)使用 `thor` 命名空间。数据库需事先迁移，部署工作流会核对当前版本与 Alembic head。
- [Commerce 清单](MAPstore/deploy/k8s-shop.yaml)使用 `shop` 命名空间。先准备[数据库](MAPstore/deploy/k8s-shop-databases.yaml)和各服务 Secret，再等待三个迁移 Job 成功。Ingress 将部分路径直接转发给业务服务，其余请求由 `shop/api:80` 转给 Commerce 网关。发布时需确认公网拒绝 `/internal` 和子路径。
- [Commerce 发布检查](MAPstore/scripts/shop_release_gate.sh)需要目标地址、支付、邮件、物流配置及真实交付证据。前端回归、配置解析和容器就绪检查都无法证明真实付款、退款或履约成功。

## 维护与历史

- [仓库规则](AGENTS.md)要求代码、测试、配置、迁移或部署变更同步更新根 README。新测试按应用放置，跨应用契约放在根目录 `tests/`。旧混合测试在 [integration/legacy/](integration/legacy/)，[历史 Commerce 工具包](integration/commerce/packs/)不会自动装入 Thor。
- [Thor 说明](thor/README.md) · [Commerce 说明](MAPstore/README.md) · [拆分设计](thor/docs/app-separation/2026-09-23-thor-commerce-hard-split-design.md) · [Agent 与工作流路线图](thor/docs/system-rsi/README.md)。设计文档包含规划中的功能。
- [2026-09-28 交付记录](thor/docs/app-separation/2026-09-28-six-block-delivery.md)保留当时的测试结果、镜像构建阻碍和生产切流条件。[旧版 README](https://github.com/QiShengZhao/MAP/blob/ac340e977f65e3d1abac7583aea7af9b4264ac1e/README.md)保留完整阶段日志。当前生产状态需通过目标环境的发布和验收记录确认。
