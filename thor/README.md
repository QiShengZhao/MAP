# Thor — 数据中台 + AI Agent

Thor 是一个可嵌入的 AI Agent 平台，通过 `application_id` 实现数据隔离，支持以插件形式接入多个垂直应用。

## 下一阶段开发规格

2026-09-20 讨论整理：以当前 Thor 为基础，规划通用应用注册、动态 Agent 群协作、Agent/Workflow 四向调用、多级执行经验记忆和全体系 RSI。

- [开发总纲与源码现状](docs/system-rsi/README.md)：产品边界、核心对象、调用/记忆/治理契约。
- [Skill、MCP 与 Harness 接入设计](docs/system-rsi/skill-mcp-harness.md)：DeepSeek Harness 借鉴边界、方法包与按需加载、受管双向 MCP、最小授权、版本证据及全体系 RSI；包含待执行专项验收。
- [已有 webfront 原型开发映射](docs/system-rsi/frontend-integration.md)：逐页承接现有页面，区分已挂载入口与可复用但未挂载的源码，不重新制作原型。
- [前端标准化 V1 规格](docs/system-rsi/frontend-standardization-v1.md)：统一 Thor 工作上下文，不按用户等级分层；细化主对话页、记忆页、跨视图关联及分阶段接线，详细设计待审阅。
- [分阶段开发与验收路线](docs/system-rsi/delivery-roadmap.md)：M0–M7 依赖、前后端交付、故障恢复及验收矩阵。

上述文档仍以设计和后续验收为主。当前已落地 M0 调用身份基础，以及 M2 的 W2W 谱系和 durable dispatch-intent 切片：新建本地 Agent Run 和 WorkflowRun 会写入不可变 Invocation 根记录；Workflow 节点和完成后联动创建的子 WorkflowRun 会写入同一根下的子记录；WorkflowRun 与 pending outbox 在同一事务提交，并由幂等 Redis relay 与 scheduler 补投。其余三种调用方向、持久等待/结果恢复、根预算、经历记忆、动态团队、前端拓扑和 RSI 发布均尚未完成，也没有生产上线声明。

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
├── alembic/               # 数据库迁移（204 文件，单线性链，head: 0212）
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

## M0 调用身份账本（部分实现）

迁移 0211 增加 ExecutionInvocation 账本，并为 Run 与 WorkflowRun 增加可空的 invocation_id。新建本地执行会原子地绑定一条根调用记录：该记录保存租户、应用、环境、目标定义、版本标识和定义摘要；Run 与 WorkflowRun 仍是唯一的状态权威。

当前 InvocationService 提供受租户和父执行事实校验的 create_root 与 create_child API。Workflow 节点和 on_complete 联动已使用它创建 Workflow→Workflow 子记录，并保留节点实例或完成后来源作为调用点；旧记录保持无调用标识。Agent→Agent、Agent→Workflow、Workflow→Agent 仍未接入。W2W 已有 dispatch outbox，但仍没有持久等待/结果记录、父级恢复、根预算或跨类型取消语义，不能据此展示完整执行图或推导这些语义。

迁移 0212 增加 PLATFORM-owned ExecutionDispatchOutbox。WorkflowRun、Invocation、节点记录和 pending intent 在一个事务写入，提交后才尝试 Redis relay；relay 使用 SQLite `BEGIN IMMEDIATE` 或 PostgreSQL `FOR UPDATE SKIP LOCKED` 领取短租约，支持过期租约回收、退避重试、最大尝试数、Redis marker 幂等命中和 scheduler 有界补投。0212 已进入单 head 迁移扫描与 T17 静态发布契约；本地 PostgreSQL 全量 T17 排练不在本次已验证证据中。该能力只保证 WorkflowRun 投递意图持久化，不等于 durable wait、exactly-once handler 执行或完整 M2。

已验证范围包括 0211/0212 独立升级与回退、根与子账本服务契约、新建 Agent Run/WorkflowRun 身份、W2W 子流程、outbox relay/重试/并发领取/scheduler 注册、Workflow API 与 Agent→Workflow 兼容回归，以及 0212 单 head 静态门禁。完整历史迁移回放仍在 0203 的 SQLite 不支持 ALTER COLUMN DEFAULT 处失败，尚未覆盖到 0211/0212；该历史迁移兼容性问题未在本次 Thor 改动中修改。

## 版本与可追溯

`AgentDef`/`WorkflowDef`/`Skill` 的内容更新自动落版本行（旧值快照），
无需调用方干预——`before_flush` 钩子（`domain/version_models.py`）挂在
`Session` 类本身，任何 ORM 更新都经过它，无旁路。

- **审计元数据**：更新路由在 `commit` 前设
  `db.info["version_created_by"]=auth.user_id`、
  `db.info["version_change_reason"]=req.change_reason`（请求体可选字段
  `change_reason`）；钩子读它填进版本行。不填则两列为空，版本快照仍正常写入。
  覆盖路由：`PUT /v1/agents/{id}`、`PUT /v1/workflows/{id}`、
  `PUT /v1/skills/{id}`、平台 `POST /v1/platform/agent/workflows/{id}/disable|enable`。
- **Playbook 持久化**：Playbook 此前只活在内存态（commerce pack 在 Python
  里 `build_playbook()` 构造），重启即丢。`register_pack` 现在保留
  `pack.playbooks`（`registry.playbooks()` 取出）；运维级种子脚本
  `python -m thor.scripts.seed_playbooks --tenant-id <tid>` 用
  `write_playbook_version`（幂等、拒绝静默覆盖）把它们落库到 `playbooks`
  表，使其成为可查询的持久 Authority。Commerce pack 缺席时如实报告 0 条。
- 监听器**故意不**在 `thor.domain.__init__` 激活，以免 Commerce（X 应用）
  反向依赖 Agent 副作用；仅 `thor.main`/`thor.execution.worker` 入口激活。

## Semantica 集成（进行中）

Thor 正在集成 [Semantica](https://github.com/semantica-agi/semantica) 作为
语义检索层，补齐记忆模块的向量检索能力（此前为纯词法 Jaccard 基线）。
分阶段进行：Phase 2 立 Semantica 为受治理 MCP 服务（env 硬隔离：sim/prod
独立实例）；Phase 3 实现 `SemanticaContextStrategy` 经 `ContextStrategy`
缝注入 Runner（worker 与 workflow agent 节点），旗标
`SEMANTICA_CONTEXT_ENABLED` 默认关、部署层开；Phase 4 扩展 RAG 治理闸
（`ChangeType.RETRIEVAL_STRATEGY`）让策略替换走 propose→人审→rollback。
密钥经 `McpServerDef` + secret_ref，不落明文。

### Phase 2 — Semantica MCP 服务（已完成）

Semantica 的原生 MCP server 只支持 stdio（JSON-RPC over stdin/stdout），
而 Thor 的 `McpClient` 只支持 HTTP。`thor/semantica_bridge/` 是一层薄
ASGI 适配器：导入 `semantica.mcp_server._handle` 并在工作线程内调度
每个 HTTP POST 请求（handler 是同步的，可能执行 spaCy/embedding 运算）。

- **镜像**：`thor/semantica_bridge/Dockerfile`（基于 python:3.12-slim，
  安装 semantica==0.6.8 + fastapi + uvicorn，单 worker — graph 是进程内单例）。
- **部署**：`docker-compose.thor.yml` 的 `semantica` 服务。graph 文件持久化
  到 `semantica-data` 卷（`SEMANTICA_KG_PATH=/data/graph.json`）。env 硬隔离：
  sim/prod 各一容器、各一 graph 文件、不共享进程状态。
- **种子脚本**：`thor/scripts/seed_semantica_mcp.py` — 仿
  `seed_commerce_operator_mcp.py`：建 least-privilege `AgentServiceAccount`
  （name=`semantica-retrieval`，scope=`memory:read`），注册 `McpServerDef`
  （name=`semantica`，url=`http://semantica:8000`），header
  `X-MAP-MCP-Agent-ID` 指向 account ID（非密钥 — runtime 每次调用时签发
  短期 JWT，不落明文）。`--verify` 可调 `tools/list` 确认 15 个工具可用。
- **可用工具**：`find_precedents`（混合相似度搜索）、`query_decisions`、
  `query_graph`、`record_decision`、`run_reasoning`、`get_graph_summary` 等 15 个。
  `find_precedents` 返回 `{precedents: [{decision: {id, scenario, reasoning,
  outcome, confidence, ...}, similarity: float, ...}]}`，Phase 3 的策略将其
  映射为 `ContextMemoryItem`。

### Phase 3 — SemanticaContextStrategy + 注入（已完成）

`thor/engine/harness/semantica_strategy.py` 中的 `SemanticaContextStrategy`
继承 `DefaultContextStrategy`，只换数据来源（词法 → 语义），不改 bin-packing
/ 预算裁剪逻辑。

- **协议缝**：`ContextStrategy.assemble` 是同步方法（Protocol 约束），
  MCP 调用是异步（httpx）。解法是鸭子类型的 `prefetch` 方法：Runner 在
  `assemble` 前调 `if hasattr(strategy, 'prefetch'): await strategy.prefetch(...)`
  。`DefaultContextStrategy` 无此属性 → 默认路径零改动。
- **降级**：`prefetch` 失败/返回空 → `assemble` 用调用方预取的词法
  `memory_items`（非静默，记 warning）。Semantica 可用时 → 语义先例替换
  词法条目（swap，不合并）。
- **注入点**：
  - `worker.py`：`SEMANTICA_CONTEXT_ENABLED` 开时构造 `SemanticaContextStrategy`
    传入 `Runner(...)`。关时传 `None`（Runner 落回 `DefaultContextStrategy`）。
  - `runner._build_history`：调 `query`（最近 4 条消息拼接）为参数执行 `prefetch`，
    再走 `assemble`。
  - `workflow._run_agent_unified`：将内联 `history = [system, user]` 替换为
    `ContextMaterial` + `assemble`，关旗时输出与旧路径逐字节等价
    （`DefaultContextStrategy` 产 `[system, user]` 无 memory 段）。
- **配置旗**：`thor_platform/config.py` → `SEMANTICA_CONTEXT_ENABLED: bool = False`
  （默认关，部署层开；Nacos `thor-config` 可覆盖）。
- **测试**：`backend/tests/test_semantica_strategy.py`（11 项：映射/降级/
  bin-packing/鸭子类型/MCP mock）。

### Phase 4 — 检索证据 + 治理闸扩展（已完成）

让 Semantica 策略替换可观测、可治理。

- **装配期检索事件**：`runner._build_history` 在 Semantica prefetch 成功后
  发射 `retrieval.result` 事件，payload 严格匹配
  `_RUNNER_RETRIEVAL_FIELDS = {tool_call_id, query, scope, cached, count,
  memory_ids, scores}`（7 key 等值强校验）。合成 `tool_call_id=
  "semantica:{run_id}:{seq}"`，`scores` 为 [0,1] 浮点。使
  `RetrievalEvidenceReceipt.from_runner_event` 可直接消费。
- **治理闸扩展**：
  - `change_gate.py`：`ChangeType` 加 `RETRIEVAL_STRATEGY`（映射 L-C，
    独立人审必选）。`ALLOWED_LEVELS` 覆盖全部 5 种 change_type。
  - `memory_rag_optimization_seam.py`：`RetrievalPolicy` 加 `strategy` 字段
    （`"lexical_v1"`/`"semantica_v1"`，白名单校验）；`ranking` 从单常量
    放宽为白名单（`"pinned_confidence_recency_v1"`/
    `"semantica_similarity_v1"`）。`_report_fingerprint` 接受 PLAYBOOK 和
    RETRIEVAL_STRATEGY 两种 ChangeType。`gate()` 中当 candidate.strategy
    ≠ baseline.strategy 时自动切用 `ChangeType.RETRIEVAL_STRATEGY`。
  - 走完整 propose→gate(人审)→approve→rollback 流程；shadow 不 apply
    到 live Runner（与现状一致）。
- **测试**：`backend/tests/test_retrieval_strategy_governance.py`（7 项：
  ChangeType 存在性/映射/ALLOWED_LEVELS 覆盖、strategy 白名单、
  ranking 白名单、装配期事件 payload 可消费、extra key 拒绝）。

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
