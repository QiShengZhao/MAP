# Thor — 数据中台 + AI Agent

Thor 是一个可嵌入的 AI Agent 平台，通过 `application_id` 实现数据隔离，支持以注册连接器接入多个应用。

## 当前拆分与连接器状态（2026-09-28）

运行内核只在 `thor/core/`，数据库路由只接受 `platform`/`agent_control`。现役 ORM、HTTP 路由和 Console 不再持有 Commerce 店铺、商家用户或资金管理 authority；这些归 Commerce 自有身份、Catalog/Order 与桌面 ERP。两套镜像输入不交叉复制源码，跨应用 HTTP 使用独立 identity/route/scope 许可，不共用内部令牌。

当前活跃 Alembic 为 `thor_0001` → `thor_0002` → **`thor_0003`**：108 表历史空库快照被冻结；0002 把旧 SellerShop/tenant commerce_kind 归档到 `legacy_commerce` 并撤销非 owner 权限；0003 增加持久 ConnectorCheckpoint/SignalObservation，当前 Thor metadata 为 109 表。207 个旧混合 revision 留在 `integration/legacy/thor_alembic_versions/`，不能直接执行或盲目 stamp。旧库必须经过 `python -m thor.scripts.adopt_database inspect|verify|adopt` 的 schema、revision、RLS、角色、备份/冻结收据门禁；Commerce 账号和店铺先完成独立复制/核对，再升级 0002。

注册 HTTP Signals/Outcome 按应用、租户、sim/prod、有效绑定和最小策略授权；游标/观察记录落 PostgreSQL，重启与重复事件保留去重事实。有效期 wire/ORM 保留明确时区，存储边界转换为冻结字段约定的 UTC-naive，修复 asyncpg 注册写入失败。`THOR_SIGNAL_CONNECTORS_ENABLED` 默认关闭；注册之外没有 Commerce 自动 feed 或全局 service-token 通道。模型/分析/Agent assertion 的跨应用接入另有分别限定的凭据。未绑定的 Outcome 保持待结算，不生成永久失败记忆。

真实隔离 PostgreSQL、Commerce Redis/HTTP 测试与发布阻断见[六块交付记录](docs/app-separation/2026-09-28-six-block-delivery.md)。本地源码/测试成功不等于镜像或生产切流；基础镜像 Docker Hub token EOF 和未提供目标环境仍阻止实际发布。下文旧拆分阶段段落与 021x 的历史测试结果是过程记录，不代表当前活跃迁移入口。

纯 Thor 历史回归已从混合测试目录归入 `tests/runtime_regression/` 和 `tests/intelligence_regression/`。owner fixture 只使用 Thor metadata，PLATFORM 与 AGENT_CONTROL 使用两个独立 SQLite 文件，并阻止访问配置中的外部服务；历史 migration 用例仍验证归档的冻结 revision，不改写其 DDL。完整 `thor/tests` **1786 passed, 1 skipped**、源码覆盖率 **57.24%**；唯一原 SQLite 行锁 skip 已由默认执行的真实 PG16 wrapper补证据。CI 对 `thor/tests` 执行 `--cov=thor --cov-fail-under=40`，仅省略测试代码，不省略运行内核、脚本或迁移；不以子集成功替代完整门禁。

`webfront/package-lock.json` 固定 Thor 自有 workspace 依赖，包含 Linux 原生 bundler 包与 registry integrity；两套frontend CI均以对应 owner 的 `npm ci --ignore-scripts` 安装。干净临时项目的锁定安装/typecheck/route/build及4个Console边界用例通过。当前Vite5/esbuild开发依赖audit仍报告2个漏洞（1 moderate、1 high），未未经兼容验证跨主版本升级，不宣称依赖审计全绿；生产静态镜像和目标发布证据仍见交付记录。

## 下一阶段开发规格

2026-09-20 讨论整理：以当前 Thor 为基础，规划通用应用注册、动态 Agent 群协作、Agent/Workflow 四向调用、多级执行经验记忆和全体系 RSI。

- [开发总纲与源码现状](docs/system-rsi/README.md)：产品边界、核心对象、调用/记忆/治理契约。
- [Skill、MCP 与 Harness 接入设计](docs/system-rsi/skill-mcp-harness.md)：DeepSeek Harness 借鉴边界、方法包与按需加载、受管双向 MCP、最小授权、版本证据及全体系 RSI；包含待执行专项验收。
- [已有 webfront 原型开发映射](docs/system-rsi/frontend-integration.md)：逐页承接现有页面，区分已挂载入口与可复用但未挂载的源码，不重新制作原型。
- [前端标准化 V1 规格](docs/system-rsi/frontend-standardization-v1.md)：统一 Thor 工作上下文，不按用户等级分层；细化主对话页、记忆页、跨视图关联及分阶段接线，详细设计待审阅。
- [分阶段开发与验收路线](docs/system-rsi/delivery-roadmap.md)：M0–M7 依赖、前后端交付、故障恢复及验收矩阵。
- [Thor / Commerce 完全拆分设计](docs/app-separation/2026-09-23-thor-commerce-hard-split-design.md)：两套源码、身份、数据库、迁移、镜像和前端独立的目标与发布门禁；用户已批准，当前按切片实施，尚未完成。
- [W2W 持久等待实现设计](docs/system-rsi/plans/2026-09-21-m2-w2w-durable-wait-design.md)：ExecutionWait、恢复代数、挂起/唤醒与故障语义。
- [A2A 持久委派设计](docs/system-rsi/plans/2026-09-22-m2-a2a-durable-delegation-design.md)：`ask_agent_*` 独立 child Run、handoff 保持同一 Run 的书面规格已批准；Task 1–8 已实现 durable 创建、child 隔离和父 Runner 原批次恢复。
- [A2A 持久委派实施计划](docs/system-rsi/plans/2026-09-22-m2-a2a-durable-delegation.md)：12 个测试先行任务，覆盖 0214、schema-4 checkpoint、Run outbox/wait、child 隔离、恢复代数、取消和故障补偿；Task 1–12 已完成本地实现、生命周期验收与 PostgreSQL 发布门禁。

最新进度以 Task 1–12 为准：Task 5–10 已提供 run→run wait/result/timeout、原子 child start、隔离执行、父原批次恢复、完整派发代数和持久取消/恢复；Task 11 已验证真实 outbox/Redis/Worker/Runner 生命周期、多级委派、丢 marker 重发、漏唤醒恢复、终态重投和兼容边界；Task 12 已完成静态、完整聚焦回归和一次性本机 PostgreSQL 迁移发布门禁。后续长段落中较早任务时点的未接线描述是阶段快照。

当前已落地 M0 调用身份基础、M2 W2W 持久派发/等待切片，以及 A2A Task 1–12：Run/Invocation/outbox/wait、schema-4 完整 tool batch、原子 child delegation、隔离 child 执行、父 Runner 精确挂起/恢复、Queue→Worker 派发、等待态取消、数据库事实恢复、真实生命周期和迁移发布门禁均已完成。`ask_agent_*` 创建独立 child Run，父执行以 `WAITING` 释放资源，并在对应 ready wait 到达后从原 `tool_call_id` 和 cursor 继续；child 还可在深度限制内继续委派。`transfer_to_*` 仍为同一 Run handoff。Task 12 的证据来自一次性本机 PostgreSQL 和本地测试，不是生产上线。其余调用方向、根预算、完整跨类型取消/等待环、稳定公共 Workflow 输出 Schema、经历记忆、动态团队、前端拓扑和 RSI 发布仍待后续任务。

2026-09-27 目录拆分后，Thor 运行内核在 `thor/core/`，Commerce 运行内核在 `MAPstore/core/`；`thor/alembic/versions/` 活跃 head 是只接受空库的 `thor_0001`。原 207 个混合 revision 原样归档在 `integration/legacy/thor_alembic_versions/`，历史链不再由 Thor 镜像执行。已有旧 revision 数据库不能直接接续该新链；adoption、真实 PostgreSQL 演练和生产发布尚未完成。Commerce 历史 pack 位于 `integration/commerce/packs/`，Thor 工具装配只有 Thor 自有工具，其他应用的工具需显式注入/注册。

Thor 已不再挂载旧 Commerce 公网代理与管理 facade，也不再自动注册 Commerce scheduler、Signals feed 或 outcome resolver。Commerce 自有网关已接通部分管理入口，Order/Support/Catalog 各自在服务内启动 Owner 维护任务；`/v1/platform/shops`、管理写审计及 Signals/outcome 正式连接器仍缺失。旧 Shop 支付回调现经远程 Order adapter 转交，不再使用未绑定的本地 stub；共享服务令牌、公网 provider URL 和历史库接续仍是切流门禁。

Outcome 结算对尚未绑定 Resolver 的域保持待结算：即使缺基线或遇外生冲击，也不提前写终态结果；候选查询只扫描当前已绑定域，避免旧未绑定决策占满批次。连接器真正注册与历史决策重新结算仍需后续验收。

Thor 空库初始基线现在包含当前 108 张 Thor 自有表（包括版本/RSI/评测模型），冻结摘要对导入顺序稳定；旧 ERP T15 模型已退出 `thor/core/observability`。应用自有/边界合并回归 289 passed，但仅限本地 SQLite/静态验证，旧库接续与 PostgreSQL RLS 未验证。

Thor 数据库路由只接受 `platform` 与 `agent_control`；所有 Commerce 表映射已从 Thor `db_bindings` 移除，向 Thor `url_of/session_maker` 请求 Commerce owner 数据库会抛错。历史 `service_client` 的 Commerce 业务客户端/本地回退移至 `integration/commerce/legacy_service_client.py`，Thor 只保留 Platform/Agent 传输；Shop 支付使用独立、无本地数据库回退的 Order HTTP adapter，未配置 Order URL 时返回 503。应用自有/边界/Commerce 信号回归的早期 301 passed 是阶段快照；任意应用连接器注册仍需补齐。

Task 3 已完成根交互 Run 创建收敛：HTTP `/v1/messages` 与 WebSocket `message.create` 共用同一异步服务；两条入口在 Session 创建或复用前，均通过 AGENT_CONTROL 逻辑库按调用者租户与 `settings.ENV` 精确解析应用并要求状态为 `active`，同时拒绝复用其他成员的 Session。Agent 注册表按 tenant/application 解析同名定义，Runner 也用同一 application 作用域加载 Agent，避免 Invocation 记录的定义与实际执行定义分叉。未注册、跨租户、错环境、inactive 或 retired 应用使用不泄露存在性的统一错误 fail closed，且不会创建 Session/Run/Invocation/Message 或入队。通过校验后，在一次平台数据库事务中写入 interactive Run、不可变根 ExecutionInvocation 和输入 Message；只有提交成功后才使用精确 workspace/application 身份入队。该服务与路由已通过分库测试夹具及本地定向验证，但不代表生产分库或 A2A durable delegation runtime 已完成验证或部署，也不修复历史缺少 Invocation 的 Run。

Task 4 已实现 Run 的 durable dispatch 基础。`ExecutionDispatchOutboxService.enqueue_run` 不提交调用者事务，而是在同一事务中校验 tenant、Run↔Invocation 唯一绑定、application，以及 tenant-scoped Run→Session 的非空 workspace；它只接受三种互斥事实：queued/generation 0 首次运行、queued/generation 0 显式手工恢复、waiting_children/精确正代数系统恢复，其他组合 fail closed。outbox schema 保持不变，不增加 workspace 或 manual-resume 列；relay 领取时重新解析 Session 与 Invocation，身份漂移按现有 lease/backoff/dead 机制受控重试，合法 intent 才把 workspace、application、generation、resume 和推导出的 manual-resume 送入队列。Redis marker 同时编码 execution kind、ID、generation 与 initial/manual/system resume mode，重复 relay 仍由同一原子 marker 去重。丢投扫描复用既有 relay，只对精确 queued generation-0 或 waiting_children 正代数 Run rearm，并拒绝 terminal、paused、awaiting-approval、旧代和 superseded intent。`recover_unqueued_runs` 仅兼容没有 outbox 的历史 queued Run，并要求 Session tenant/workspace/application 与 Run 完全一致；paused Run 恢复同样先解析精确身份，并在 paused→queued 的同一事务中把唯一 generation-0 outbox 从 initial（包括 relay 中途崩溃留下的 in-flight 状态）原子转换为 pending manual intent，或为具有完整 legacy Invocation 的 Run 新建 intent，提交后再 best-effort relay。Redis 暂时不可用时 manual intent 保持可重试，丢投扫描不会把它退回 initial 模式。Worker 在获得执行锁后、调用 Runner 前重新读取 Run/Session/Invocation/outbox，只有 queue payload 的 identity、generation 和 resume mode 与当前 durable facts 完全一致才执行；被 manual intent 取代但仍滞留 Redis/Pending Entry List 的 initial 消息，以及落后于 Run 当前 `dispatch_generation` 的 running 消息，均按 stale 完成自己的 ACK/marker，不会再次执行；同代 running 消息仍允许 PEL 接管以保留 Worker 崩溃恢复。Worker 在释放任何执行锁后都可触发统一 relay，并按完整 marker 事实完成 ACK/删除。该能力已本地测试，尚不等于 child Run/wait 或完整 A2A 运行时。

Task 4 质量修正已将 HTTP/WebSocket 新建 root Run 的 generation-0 outbox 纳入 Run/Invocation/Message 创建事务；outbox 写入失败整体回滚，提交后的 relay 异常不将已提交创建转为错误响应。重试耗尽的 Run intent 以受 tenant、Invocation、application、generation 和当前状态约束的条件更新结束对应执行，并在同一事务写入脱敏、单一序号的 `run.failed` 事件；历史 dead 记录由 scheduler 重复补偿，不能覆盖 running、终态或新代数。WebSocket 与 SSE 在 Pub/Sub 超时后按 tenant/run/sequence 补查数据库事件，覆盖终态提交与实时订阅之间的空窗。legacy 修复在 SQL 中先排除 outbox 再限流，避免旧记录占满扫描窗口。Worker 续租失败/异常时取消执行；Run 的 SessionDiscipline 在每次 commit 前以锁 token 续租，失去所有权即 rollback/取消，ACK 前还会做最终 token 校验，因此即使执行器吞掉取消也不确认消息。Runner.emit 只在当前事务写 RunEvent 并缓冲发布，带锁事务提交成功后才 best-effort relay Redis/Kafka；提交失败会丢弃缓冲，杜绝未提交终态的幽灵事件。ACK/XDEL 只清理当前 entry 拥有的 marker。所有行为均按至少一次执行设计，已经发生的外部副作用仍需工具幂等键。

Task 5 已在同一 `ExecutionWait`/Run outbox 协议上增加 run→run wait 创建、终态结算和超时原语。创建路径按 tenant+ID 重新读取父子 Run 与双方 Invocation，拒绝 phantom、非 Agent、非 delegation、跨交互身份和错误 lineage；完成、失败和取消结果规范为稳定 schema-1 公共载荷，首次结算后不可覆盖，并只在父 Run 状态和正恢复代数精确匹配时创建唯一 resume intent。超时保存 `ready/timed_out` wait 并返回提交后取消信号，不修改 child Run 的真实状态或输出。PostgreSQL 统一使用 parent Run→wait(id) 锁序。该切片仍未把 `ask_agent_*` 接到 child Run 创建与 Runner 批次恢复，因此不是完整 A2A 运行时。

Task 6 新增原子 `AgentDelegationService.start`。服务对 parent Run 加锁并校验 tenant-scoped Session/workspace/user/application 与父 Invocation；Agent Registry 新增永不 fallback 的精确查询，target 必须是启用且 `as_tool` 的已暴露 Agent。Invocation 深度计算逐级按 tenant 读取，验证唯一根、缺失父项、跨租户链、环和遍历上限。通过后在一个事务写 child delegation Run、child Invocation、run wait、child generation-0 outbox、父 schema-4 pending batch，并推进父正代数及 `waiting_children`；失败回滚全部事实。重复相同 callsite/target/question 返回原 child，漂移拒绝；handoff 后当前 caller 不必等于根 Invocation 初始 Agent。Task 7 已把该持久事实接到隔离 child 执行，Task 8 已连接父侧创建与恢复消费。

Task 7 在 Runner 内按 execution mode 隔离 delegation child。输入只接受固定 schema-1 question/caller/max-turns 契约，history 只含目标 instructions 和 question；Session Message、summary、memory、Skill、用户可见 Message、摘要更新和记忆候选均不进入 child 路径。目标 Agent 使用 exact lookup，当前 Policy/工具/审批/沙箱/配额照常重新解析。child 成功、失败和取消以不可变 schema-1 output 与 wait settlement/父 resume intent 原子提交；失败 output 与新增 `agent.delegation.result` 事件不复制问题正文、秘密或堆栈，child 自身的通用 run/model/tool/approval 事件保持既有语义。超时或取消 wait 不会被迟到 child 改写。

Task 8 将父 `ask_agent_*` 从 `_run_sub_agent` 内联循环切换为 durable child Run。Runner 在执行任何含委派的模型 tool batch 前持久化原 assistant message、完整调用顺序、cursor、结果和 evidence；普通工具和 handoff 完成后原子推进 cursor。delegation service 可把提交权交还 Runner，使 child/wait/checkpoint、脱敏 created/waiting 与兼容 start 事件都经过 Worker lease fencing 后一次提交。精确系统恢复验证正代数和 schema-4 耐久事实：首次从 `waiting_children` + ready wait 启动；若 wait 消费提交后进程崩溃，同 generation 队列消息可在 `running` 状态凭 consumed wait 与已完成原 call 的 checkpoint 证明继续。稳定 child 结果作为原 `tool_call_id` 的 tool message，在同一提交消费 wait、推进 checkpoint 并发安全 resumed/result 与兼容 end 事件；失败、取消和超时结果不会自动终止父 Run。批次未完成前不重新查询模型，完成时从持久 evidence 重建一次完整 turn 证据、执行原 turn termination、清除回执并耐久写入下一 turn。恢复使用数据库事件最大序号，不会因旧 checkpoint 回退 `RunEvent.seq`；WAITING 不写 `finished_at`，但释放沙箱并刷新 usage。Task 8 聚焦与相邻组合回归为 169 passed、4 warnings。

Task 9 补齐 Agent Worker 调用 Runner 时丢失的 `manual_resume` 与 `dispatch_generation`。Queue 仍只接受 initial `(resume=false, manual=false, generation=0)`、manual `(true,true,0)` 和 system `(true,false,positive)` 三种 Run 消息；Worker 获取锁后由 outbox service 按 tenant、Run/Session/Invocation、workspace、application、mode 和 generation 重新核对，合法消息把三项事实完整传入 Runner，非法或旧代消息作为 stale ACK，同代 running PEL 消息可接管，失锁消息保持 pending。管理员 resume 继续复用 tenant-scoped `_requeue_paused_run`，生成唯一 generation-0 manual intent；WorkflowRun 路径未改变。组合回归为 174 passed、4 warnings。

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
├── packs/                 # Thor 自有 Domain Pack；Commerce 历史 pack 在 integration
├── connectors/            # 注册 Signals/Outcome HTTP 连接器与持久状态
├── data/                  # 数据中台（lake · eventbus · analytics）
├── analytics/             # 三期数据面（ddl · ingest · doris）
├── scheduling/            # 调度注册器与定时任务
├── alembic/               # 3 个活跃 revision，head: thor_0003；旧链归档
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
| `THOR_AGENT_ENV` | Agent 注册/执行环境（sim/prod）；`ENV=production` 时必须设 `prod`，平台 API、Agent API、Worker 不匹配则拒绝启动 | 开发默认 `sim` |
| `THOR_CONTROL_PLANE_POLICY_ENABLED` | 控制面策略灰度开关 | `false` |
| `THOR_SECRET_RESOLVER_TYPE` | 密钥解析器（env/file） | `env` |
| `NACOS_DATA_ID` | Nacos 配置中心 dataId | `thor-config` |

生产环境样例与 Thor Compose/K8s 清单显式传 `THOR_AGENT_ENV`。平台镜像 `PYTHONPATH` 仅为 `/srv`，避免遮蔽 Python 标准库 `platform`；源码输入仅复制 Thor，Commerce 只作为显式可选 HTTP 上游。仍须通过真实镜像构建、目标环境配置、备份和发布后入口验收，才可声明独立部署。

## application_id 桥接

Thor 通过 `application_id` 实现与垂直应用（如 Commerce）的数据隔离：
- API 请求携带 `application_id` → Run → Queue → Worker → Runner 全链路传递
- 控制面根据 `application_id` 查询 bindings → connectors → 工具注册表
- 每个 application 可独立注册 AccessPolicy（allow/deny/approval）

## M0 调用身份账本与 M2 持久调用（部分实现）

迁移 0211 增加 ExecutionInvocation 账本，并为 Run 与 WorkflowRun 增加可空的 invocation_id。新建本地执行会原子地绑定一条根调用记录：该记录保存租户、应用、环境、目标定义、版本标识和定义摘要；Run 与 WorkflowRun 仍是唯一的状态权威。

当前 InvocationService 提供受租户和父执行事实校验的 create_root 与 create_child API。Workflow 节点和 on_complete 联动已使用它创建 Workflow→Workflow 子记录，并保留节点实例或完成后来源作为调用点；Agent-as-tool delegation 也已创建独立 child Run、child Invocation、wait 与 outbox，并按原 tool batch 精确恢复。旧记录保持无调用标识；Agent→Workflow 与 Workflow→Agent 仍未接入。W2W 与 A2A 已有 dispatch outbox 和持久 wait/result，但仍没有根预算、完整跨类型取消/等待环或稳定公共 Workflow 输出 Schema，不能据此展示完整四向执行图或推导完整 M2 语义。

迁移 0212 增加 PLATFORM-owned ExecutionDispatchOutbox。WorkflowRun、Invocation、节点记录和 pending intent 在一个事务写入，提交后才尝试 Redis relay；relay 使用 SQLite `BEGIN IMMEDIATE` 或 PostgreSQL `FOR UPDATE SKIP LOCKED` 领取短租约，支持过期租约回收、退避重试、最大尝试数、Redis marker 幂等命中和 scheduler 有界补投。为兼容早期迁移调用当前 `Base.metadata.create_all` 的全新数据库路径，0212 只接受严格的 0212 唯一键形态或完整的 0213 代数唯一键后继形态，混合/缺约束结构仍 fail closed。0212 已进入单 head 迁移扫描与 T17 静态及 PostgreSQL 发布契约。该能力只保证 WorkflowRun 投递意图持久化，不等于 exactly-once handler 执行或完整四向 M2。

迁移 0213 增加 PLATFORM-owned ExecutionWait，并为 WorkflowRun 与 ExecutionDispatchOutbox 增加 dispatch_generation；outbox 唯一键扩展为本地执行加恢复代数。WorkflowEngine 不再轮询同步子流程：未就绪节点保存为 `waiting`，父运行保存为 `waiting_children` 并返回 handled outcome；子终态在提交事务中保存结构化结果和恢复 intent。Worker 通过 Lua 原子完成 ACK、流记录删除和当前代数 marker 清理，队列不再用无条件 MAXLEN 裁剪尚未确认的消息；scheduler 会把数据库仍处于可投递状态、但 Redis marker 已丢失的 dispatched intent 重新置为 pending。恢复 intent 在父执行锁仍存在时保持 pending，父 Worker 释放锁后才执行低延迟 relay，避免 scheduler 抢先投递并被并发 Worker 误确认。系统正代数恢复只允许精确匹配 `waiting_children`，管理员手工恢复则使用显式 `manual_resume` 且只接受 generation 0 的 `queued` 运行；终态、迟到或伪造的恢复消息返回 `stale`。scheduler 还会补偿终态子流程、已 ready 但漏派发的 wait 和超时 wait；超时不会把子流程伪装为已取消。该能力提供可恢复的至少一次投递，但仍不承诺 handler exactly-once，也不等于完整 M2。

迁移 0214 增加 durable Agent delegation 的 Run 基础字段和 `execution_mode` 约束，并按 `queued → running → awaiting_approval → paused → waiting_children → completed → failed → cancelled` 的固定顺序为 PostgreSQL `runstatus` 显式加入 `waiting_children`。兼容形态只接受 `INTEGER`、`VARCHAR(11)` 和 `JSON` 精确物理类型，拒绝 BIGINT/SMALLINT/CHAR/JSONB 等近似类型；标量默认值必须是完整匹配的 `0` 或小写 `'interactive'`，仅允许无害外层括号和规范 PostgreSQL cast，任何拼接、算术、尾随 token、注释或非小写模式字面量都会 fail closed。PostgreSQL 路径通过 `pg_class`、`pg_namespace`、`pg_attribute` 和 `pg_type` 解析实际 `runs.status` 类型 OID，要求表和枚举位于同一目标 schema，并对枚举和表 DDL 使用引号及 schema 限定，避免同名 schema、`search_path` 或 `pg_temp` 影子对象。重复升级保留已有 owned marker，归属记录冲突时 fail closed。回退在存在等待行时 fail closed；无等待行且对象归属明确时会重建旧枚举、保留旧状态行和业务字段，并只移除 0214-owned 对象。风险限流与租户策略并发统计都把 `waiting_children` 视为活跃 Run；它不是终态，也不在本任务中持有 Worker slot。默认配置为最大委派深度 8、等待超时 900 秒，零值、负值、布尔值和非整数均拒绝启动配置。

Task 1 已在本地通过 ORM/SQLite 迁移、状态机、配置、配额和迁移图定向测试，`check_alembic_revisions.py` 报告单 head 0214/206 个迁移。Task 2 已通过 checkpoint/Runner 定向测试，覆盖 schema-4 精确往返、schema 1–3 兼容、畸形批次 fail closed、防御性复制、旧审批字段隔离、最终 result/receipt 的真实数据库重载、非最终 result/evidence 与 cursor 的同写、提交后显式发布、回滚不发布、并发 writer CAS，以及 S3 溢出与 pending batch 的组合往返。对象存储断言使用本地模拟存储，不是生产 S3 验证。Task 4 的目标 outbox/queue 套件已本地通过，覆盖 producer 身份校验、三类 Run 派发真值表、claim-time workspace 解析、重复 relay、marker 模式隔离、Run 丢投 rearm、legacy 修复和 paused Run 恢复。Task 10 已把 waiting parent/active waits 的持久取消置于 Redis child 信号之前，并让一个恢复扫描以独立 mapper 处理 W2W 和 A2A 的终态、超时及漏失 resume intent；取消、恢复与父 Runner 消费共用完整 A2A receipt 身份/结果校验，矛盾记录会关闭失败父 Run 的全部 active waits。Task 11 验证了 root→child→grandchild 的真实本地派发生命周期及兼容边界。Task 12 在一次性本机 PostgreSQL 15 上运行完整 T17：`gate_passed=true`，48 项检查覆盖全链升级、三轮 custom-format dump/restore、固定版本升级/降级/重升级、0214 同名 schema 隔离、错误枚举/错误默认值拒绝、等待行降级拒绝和旧状态行无损往返。期间发现并修复 0196 依靠异常吞掉缺失约束的事务错误：现在按实际列集合识别旧/新唯一约束，兼容历史库与当前元数据 bootstrap；独立 PostgreSQL 回归同时覆盖新形态幂等和旧形态往返。T17 夹具也改为使用可存储但语法不兼容的畸形默认值，并补齐 delegation fixture 的 tenant 外键前置数据。完整聚焦回归为 563 passed、1 skipped、5 warnings（1934.81 秒），另有最终 0196 PostgreSQL 新旧形态专项 2 passed；静态 compileall、单 head 扫描与 whitespace gate 通过。本次没有生产部署，也未验证生产 PostgreSQL/Redis/S3；完整四向调用、根预算和系统级 RSI 后续阶段仍未完成。

Task 10 的取消边界只对 `waiting_children` 做持久状态迁移；queued/running/awaiting-approval/paused 保留历史 Redis cooperative cancel 行为。持久取消会先按 tenant 与 parent→wait 锁序核验 child Run/Invocation，再在同一事务取消父 Run 和全部 active waits；提交成功后才发送父子 Redis 信号。若 child 信号失败，重复取消会幂等返回 child ID 以便重试。晚到 child 结果无法再结算 cancelled wait。统一 scheduler scan 内部显式分派 W2W 与 A2A：A2A 从 child Run 的真实终态和规范化 schema-1 output 结算结果，对到期 wait 写 `ready/timed_out` 并创建父 exact-generation resume intent，提交后才通知 child 取消，且不改写 child 状态或输出。恢复修补和父 Runner 消费都会重新验证 ready wait；伪造的提前 timeout、矛盾 child output 或身份漂移不会进入父工具结果。

Task 2 本次收尾验证：checkpoint/Runner 聚焦套件 101 passed，Runner/S3 邻接回归 32 passed，均只有既有依赖弃用警告。`commit=False` 保存返回 detached candidate，事务回滚不会污染调用方 checkpoint；direct save/load 都校验 pending/receipt turn 与外层 checkpoint turn 一致；Runner 恢复并单调跟踪已发布 checkpoint 版本，拒绝逆序或同版本冲突 publication，默认路径在同一 `SessionDiscipline` lock 内完成 commit 与 publication。对象存储仍为本地模拟，未增加生产 S3 或完整 A2A 运行时声明。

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
./.venv-test/bin/pytest -q --no-cov thor/tests
```

命令从仓库根目录执行。Thor 自有测试位于 `thor/tests/`；Commerce 回归归 `MAPstore/tests/`。原 `backend/tests/` 的历史混合回归已归档到 `integration/legacy/backend_tests/`，不能视为 Thor 或 Commerce 的独立测试套件。

## 部署

### `report_subscriptions` 所有权切换（尚未执行实库迁移）

此表由 Thor PLATFORM 数据平台拥有，Thor API 与分析任务均使用平台数据库；Commerce Support 的旧表仅为历史遗留。迁移脚本 `thor/scripts/migrate_report_subscriptions.py` 不创建 schema、不删除源表或源记录。须先用 Thor Alembic 在平台库创建目标表，再暂停该表写入并设置仅限本次操作的 `THOR_REPORT_SUBSCRIPTIONS_SOURCE_ADMIN_URL`（旧 Support PostgreSQL）和 `THOR_PLATFORM_DATABASE_ADMIN_URL`（Thor 平台 PostgreSQL）。在受控运维环境按顺序执行：

```bash
python -m thor.scripts.migrate_report_subscriptions copy
python -m thor.scripts.migrate_report_subscriptions verify
```

核对计数及应用读写切换后，再显式执行 `python -m thor.scripts.migrate_report_subscriptions revoke-source`；它会在锁定源表时复核数据一致，再撤销 `support_runtime` 的表权限，权限仍可经继承角色获得时会失败关闭。不要提前撤权。旧 Support 表和数据保留用于回滚/审计，不由 Commerce bootstrap 操作。当前只通过 SQLite 行为测试及静态审阅，未执行 PostgreSQL 演练；必须先在备份可恢复的预生产库验证锁行为、角色继承、权限、写冻结及回滚方案，不能把脚本存在视为迁移完成。

- Docker: `thor/Dockerfile.platform`（Platform API）, `thor/Dockerfile`（Agent）
- K8s: `thor/deploy/k8s.yaml`（namespace: `thor`）
- Nacos: dataId `thor-config`
- Doris: database `thor_analytics`
- MinIO: buckets `thor-raw`, `thor-datasets`, `thor-models`

Commerce 事件 Signals worker 由 Thor Agent 生命周期管理，通过 `CATALOG_SERVICE_URL` 调用 Commerce `/internal/catalog/signals/published-events`，并使用内部服务令牌；Thor 只接收值 DTO，不导入 Commerce ORM。默认受 `EVENT_SIGNAL_FEED_ENABLED` 关闭。Commerce 端分页/鉴权合同和 Thor 聚合器有本地测试，部署凭据及真实端到端运行仍待验证。当前滚动聚合保存在进程内，尚无跨 worker 共享状态或持久消费 checkpoint。
