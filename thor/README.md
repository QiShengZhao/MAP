# Thor — 数据中台 + AI Agent

Thor 是一个可嵌入的 AI Agent 平台，通过 `application_id` 实现数据隔离，支持以插件形式接入多个垂直应用。

## 架构

```
thor/
├── platform/              # Platform API (FastAPI, port 8000)
│   ├── main.py            # 入口：thor.platform.main:app
│   ├── routes_platform.py # 平台管理路由
│   └── routes_site.py     # 站点路由
├── main.py                # Agent Service (FastAPI, port 8030)
├── domain/                # 领域模型（agent_defs, runs, sessions, tenants, users, billing…）
├── execution/             # Worker · Runner · 状态机 · Pause/Resume · Workflow
├── control_plane/         # 控制面：contracts · registry · policy · runtime · transport
├── intelligence/          # Eval Registry · Outcome · Reward · Experiment · Governance
├── engine/                # Loop · Graph · Harness · RSI · Eval · Reward
├── packs/                 # Domain Pack（platform · commerce[条件] · seo）
├── data/                  # 数据中台（lake · eventbus · analytics）
├── analytics/             # 三期数据面（ddl · ingest · doris）
├── scheduling/            # 调度注册器与定时任务
├── alembic/               # 数据库迁移（188 文件，单线性链，head: 0198）
├── Dockerfile             # Agent 独立镜像
├── Dockerfile.platform    # Platform API 镜像
└── deploy/                # K8s 部署（namespace: thor）
```

## 快速启动

```bash
# 完整栈（Thor + Commerce + 基础设施）
cp .env.example .env
docker-compose up -d

# 仅 Thor
cp thor/.env.example .env
docker-compose -f docker-compose.thor.yml up -d
```

## 关键环境变量

| 变量 | 说明 | 默认值 |
|---|---|---|
| `DATABASE_URL` | PLATFORM 库连接串 | `postgresql+asyncpg://...@postgres:5432/agent_platform` |
| `AGENT_CONTROL_DATABASE_URL` | AGENT_CONTROL 库连接串 | 同 DATABASE_URL |
| `THOR_AGENT_ENV` | Agent 运行环境（sim/prod） | `sim` |
| `THOR_CONTROL_PLANE_POLICY_ENABLED` | 控制面策略灰度开关 | `false` |
| `THOR_SECRET_RESOLVER_TYPE` | 密钥解析器（env/file） | `env` |
| `NACOS_DATA_ID` | Nacos 配置中心 dataId | `thor-config` |

## application_id 桥接

Thor 通过 `application_id` 实现与垂直应用（如 Commerce）的数据隔离：
- API 请求携带 `application_id` → Run → Queue → Worker → Runner 全链路传递
- 控制面根据 `application_id` 查询 bindings → connectors → 工具注册表
- 每个 application 可独立注册 AccessPolicy（allow/deny/approval）

## 测试

```bash
cd thor
python -m pytest -c pytest.ini ../backend/tests/ -q
```

## 部署

- Docker: `thor/Dockerfile.platform`（Platform API）, `thor/Dockerfile`（Agent）
- K8s: `thor/deploy/k8s.yaml`（namespace: `thor`）
- Nacos: dataId `thor-config`
- Doris: database `thor_analytics`
- MinIO: buckets `thor-raw`, `thor-datasets`, `thor-models`
