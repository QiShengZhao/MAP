# MAP

MAP 是一个包含两个独立应用的 monorepo：Thor 提供数据中台与 AI Agent 能力，Commerce 提供多商户跨境电商能力。两者共享基础设施，但不共享业务数据库或业务 ORM 写入。

## 应用与边界

| 应用 | 目录 | 职责 |
| --- | --- | --- |
| Thor | `thor/`、`thor_platform/` | Platform API、数据治理、AI Agent、通用运行时与迁移 |
| Commerce | `MAPstore/` | 商品目录、订单、支付、履约、客服、商家 ERP 与买家 Shopfront |

Commerce 的四个服务各自拥有数据库；跨服务访问只能通过已认证的 HTTP RPC 或 outbox。ERP 是桌面 Web 产品；买家 Shopfront 支持桌面和移动浏览器，ERP 中的移动预览仅代表买家商城。

## 目录

```text
thor/                 Thor 平台、Agent、迁移与部署定义
thor_platform/        Thor 与 Commerce 共用的平台运行时
MAPstore/             Commerce 服务、前端、领域模型、部署定义
docker-compose.yml    完整开发栈
docker-compose.thor.yml
docker-compose.shop.yml
```

具体运行说明分别见 [Thor README](thor/README.md) 与 [Commerce README](MAPstore/README.md)。

## 当前开发状态

Commerce 2026-09-22 修复：买家结算原样回传服务端 `quote_snapshot`，下单参数采用必填快照类型；平台商城管理恢复 `/v1/platform/*` 鉴权代理，业务操作仍通过 HTTP 交给 Catalog/Order/ERP 数据所有者。支付通道审计恢复写入 ERP，保留请求追踪并避免修改调用者元数据。缺失或变更报价、费用不完整时仍拒绝下单。部署配置补全身份入口和 Catalog 路由；前端测试不再依赖机器上的临时依赖目录。最新命令、结果和未验证边界统一记录于 [本轮验证记录](docs/verification/commerce-20260922/README.md)，不代表已生产上线。

最新进度：A2A 已完成 Task 1–12 的本地实现与发布门禁验收。Task 5–10 依次落地 run→run wait/result/timeout、原子 child 创建、隔离 child 执行、父原 tool batch 恢复、完整派发代数，以及持久取消/恢复扫描；Task 11 已用真实 outbox→Redis Stream→Worker→Runner 链验证 root→child→grandchild、marker 丢失重发、child 完成后漏唤醒、系统恢复和终态重投，父 Run 最终完成且没有重复 Message、事件、模型调用或记忆副作用。Task 12 在一次性本机 PostgreSQL 15 上完成 T17 全链升级、备份/恢复、固定版本往返和 0214 fail-closed 场景，并修复 0196 在当前元数据 bootstrap 下盲删不存在约束导致事务中毒的问题；这仍不是生产部署或上线声明。下方较早任务时点的未接线描述仅保留为阶段证据。

Thor 已完成 M0 调用身份账本、M2 的 Workflow→Workflow 持久派发与等待/结果恢复切片，以及 A2A 持久委派计划 Task 1–12。0214 为 `Run` 增加委派模式、输入/输出载荷与派发代数，`waiting_children` 进入 Run 状态机和并发配额统计；schema-4 checkpoint 保存原 assistant 消息、完整有序 tool batch、cursor、结果、evidence 与完成回执，并以 CAS 和提交后发布避免 stale writer 覆盖。`ask_agent_*` 已通过真实本地派发链完成多级委派与原批次恢复；`transfer_to_*` 仍保持同一 Run，Agent→Workflow、Workflow Agent 节点与 W2W 兼容回归通过。PostgreSQL T17 的 48 项检查已在临时本机实例通过，静态迁移图为单 head 0214/206 个 revision；A2W/W2A、根预算、稳定公共 Workflow 输出契约、经历记忆、动态团队、前端拓扑和 RSI 发布仍待完成，也没有生产部署声明。详细边界与验证证据见 [Thor README](thor/README.md) 和 [System RSI 路线](thor/docs/system-rsi/delivery-roadmap.md)。

Task 2 本次收尾验证：checkpoint/Runner 聚焦套件 101 passed，Runner/S3 邻接回归 32 passed，均只有既有依赖弃用警告。`commit=False` 回滚不再推进调用方 checkpoint，direct save/load 会拒绝批次 turn 漂移，Runner 以已发布 checkpoint 版本拒绝逆序或冲突 publication；这是本地测试证据，不代表完整 A2A 运行时或生产部署。

Task 3 已将 HTTP `/v1/messages` 与 WebSocket `message.create` 收敛到同一个根执行创建服务：两条入口先通过 AGENT_CONTROL 逻辑库按调用者租户与 `settings.ENV` 精确解析控制面应用注册，仅允许 `active` 应用，并拒绝复用其他成员的 Session；Agent 定义按 tenant/application 选择，Runner 执行使用同一应用作用域，避免同名 Agent 串用。校验通过后，在一次平台数据库事务中原子创建 interactive Run、不可变根 ExecutionInvocation 与输入 Message，提交成功后才按精确 workspace/application 身份入队。未注册、跨租户、错环境、inactive 或 retired 应用统一 fail closed，且不会泄露目标是否存在。该实现已完成分库测试夹具与本地定向验证，但不代表生产分库、A2A durable delegation runtime 已完成验证或部署；历史缺少 Invocation 的 Run 也不会在本任务中修复。

Task 4 已把 Agent Run 的持久派发生产与恢复基础接入 `ExecutionDispatchOutbox`：`enqueue_run` 在调用者事务中验证 tenant、Run、Invocation、application 与 tenant-scoped Run→Session workspace，并严格区分 generation-0 首次派发、generation-0 显式手工恢复和正代数 `waiting_children` 系统恢复；outbox 不复制 workspace 或 manual-resume 列。relay 领取 Run intent 时重新解析并核对 Session workspace/application，把完整身份和推导出的恢复模式传入队列；Redis marker 由 kind、execution ID、generation 与恢复模式共同区分。丢投补偿只重置仍处于精确可投递状态且 marker 已丢失的 Run intent，拒绝终态、paused、awaiting-approval、旧代及 superseded intent。旧 `recover_unqueued_runs` 只兼容没有任何 outbox 的历史 queued Run，并在 workspace/application 缺失或不匹配时 fail closed；paused Run 手工恢复会在同一事务中把 Run 转回 queued，并把唯一 generation-0 durable intent 原子转换或创建为 `manual_resume=true`，提交后再 best-effort relay，因此 Redis 故障不会退回 initial 模式。Worker 在执行 Run 消息前还会以当前 Run/Session/Invocation/outbox 事实校验 generation 与恢复模式；遗留在 Redis/Pending Entry List 中、已被 manual intent 取代的 initial 消息或落后于 Run 当前代数的消息只会按 stale 确认，不会再次调用 Runner；同代 running 消息仍可用于 Worker 崩溃后的 PEL 接管。这些是本地实现与测试结果，不表示 child Run/wait、完整 A2A 生命周期或生产部署已经完成。

Task 4 可靠性补充：新建 HTTP/WebSocket root Run 现在将 Run、Invocation、Message 和 generation-0 outbox 在同一事务提交，提交后的 relay 失败保留可重试 intent 并正常返回创建结果。Run 投递重试耗尽时，匹配租户、调用身份、应用、当前代数与等待状态的执行以 `dispatch_dead` 失败结束，并在同一事务写入脱敏的唯一 `run.failed` 事件；scheduler 也处理历史 dead intent，且先在 SQL 排除 outbox-backed Run 再限制 legacy 扫描批次。WebSocket 与 SSE 在 Pub/Sub 空窗时会按租户补查数据库终态事件，避免订阅建立竞态或 Redis 故障令客户端永久等待。Worker 续租失败或异常会取消当前执行并保留未确认消息；Run 的每次提交和 ACK 前都以当前锁 token 续租校验，失去所有权后回滚未提交状态。Runner 事件先作为 RunEvent 随业务事务提交，只有带锁提交成功后才 best-effort 发布 Redis/Kafka，避免回滚事务产生“幽灵完成”通知。队列完成操作仅删除属于当前 entry 的 marker，保留新补投消息的 marker。上述保障仍是可恢复的至少一次投递，不承诺外部工具副作用恰好执行一次。

Task 5 已在既有 `ExecutionWait` 协议上增加独立的 run→run 等待代数。创建 wait 会按 tenant+ID 从数据库重新解析父子 Run 与双方 Invocation，拒绝不存在的对象、非 Agent 目标、跨 Session/User/Application、非 delegation 模式、错误 root/parent/callsite 和非正恢复代数；幂等重试保持首次 deadline。子 Run 的 completed/failed/cancelled 结果被规范为稳定 schema-1 公共载荷，额外 trace/stack 字段不会进入父结果，首次结算不可覆盖；精确处于 `waiting_children` 且代数相同的父 Run 只获得一个 durable resume outbox。超时记录为 wait `ready` + `timed_out`，返回提交后取消信号但不伪造 child Run 终态或输出。该服务不提交调用者事务，PostgreSQL 路径统一先锁父 Run、再按 ID 锁 wait；Task 6–8 已将其接入 delegation 创建、child 终态和父批次恢复。

Task 6 新增 `AgentDelegationService`，把一次 `ask_agent_*` 的 child Run、不可变 child Invocation、run→run wait、generation-0 dispatch outbox、父 schema-4 pending batch、父正恢复代数和 `waiting_children` 状态放入同一提交。服务锁定 tenant-scoped parent Run，校验 Session/workspace/user/application、父 Invocation 完整谱系、当前 caller 和精确 target 授权；target 必须启用、`as_tool` 且确实在本轮 Agent Registry 暴露集合，未知名称不会 fallback 到默认 Agent。Invocation 深度迭代校验唯一根、缺失父项、跨租户链和环，并在写 child 前执行上限。相同 callsite/target/规范化 question 的重试复用既有 child/wait/outbox，参数漂移 fail closed；任一创建边界失败整体回滚。handoff 后的当前 caller 可继续在同一根 Run 内委派，不会被错误要求等于根 Invocation 的初始 Agent。Task 8 已将该服务接入父 Runner；队列到 Worker 的完整恢复事实仍由 Task 9 收口。

Task 7 按 `Run.execution_mode` 在 Runner 输入和终态边界分流。delegation child 严格校验 schema-1 input 与服务端固定 `max_turns=8`，只用目标 Agent instructions 和结构化 question 构造 history，不读取 Session Message、summary、memory 或 Skill；目标 Agent 每次从当前 tenant/application Registry 精确解析，禁用或删除后不会 fallback。模型、当前 Policy、工具、审批、沙箱、配额和独立 UsageMeter 仍复用正常执行路径。成功、失败、取消在锁定 child 后只写一次 schema-1 `output_payload`，与 wait 结算及父 resume intent 同事务提交；失败诊断固定脱敏，不写用户可见 Message、会话摘要或记忆候选。迟到终态不会覆盖 timed-out/cancelled wait 或复活终态父 Run。

Task 8 在父 Runner 中先持久化完整有序 tool batch，再逐项执行。普通工具与 `transfer_to_*` 仍沿用同一 Run 路径；遇到 `ask_agent_*` 时调用 `AgentDelegationService.start`，在 Worker 的 lease-fenced commit 内原子提交 child/wait/checkpoint、安全 created/waiting 事件及兼容 `agent.tool.start`，然后返回非终态 `WAITING`。系统恢复接受首次 `waiting_children` + ready wait，也接受同 generation 消费提交后崩溃造成的 `running` 重投，但都要求 schema-4 checkpoint 与已完成原 `tool_call_id` 的耐久证明。child 的 completed/failed/cancelled/timed_out 公共结果都映射回原调用，在同一事务消费 wait、推进 cursor/checkpoint，并写安全 result/resumed 与兼容 `agent.tool.end`；剩余批次完成、重建完整 turn evidence、执行本轮 termination、消费回执并耐久推进到下一 turn 后才再次请求模型。恢复不会回退 RunEvent 序号，已完成工具不会因进程重启重复执行；`WAITING` 保留状态/checkpoint、无 `finished_at`，同时释放沙箱并刷新 usage。Task 8 聚焦与相邻组合回归为 169 passed、4 warnings。

Task 9 将队列 payload 中的 `resume`、`manual_resume` 和 `dispatch_generation` 原样传给 Agent Runner；此前 Worker 只传 `resume`，会让合法 manual/system resume 在 Runner 侧丢失代数事实。RunQueue 的三态校验、outbox claim-time tenant/workspace/application/mode/generation 核对、同代 running PEL 接管、旧代/错误模式 stale ACK、暂停 Run 的 tenant-scoped Session/Invocation 解析及 generation-0 manual intent 均复用 Task 4 已落地的单一实现。Worker 在持有 Run 锁时验证 durable delivery，失锁不 ACK，释放锁后再 relay；WorkflowRun 参数传递保持不变。Queue、pause/resume 与 dispatch outbox 组合回归为 174 passed、4 warnings。

Task 10 将 `POST /v1/runs/{run_id}/cancel` 接入持久 delegation 取消：对 `waiting_children` 父 Run 先按 parent→wait 稳定锁序核验 tenant/session/user/application/Invocation/child mode，在同一事务把父 Run 和全部 active waits 标记为 cancelled 并提交，随后才发送父子 Redis 取消信号；queued/running/awaiting-approval/paused 仍保持原有协作式 Redis 取消语义。晚到 child 终态看不到 active wait，因此不会创建父 resume intent。现有 scheduler tick 继续调用单一 `ExecutionWaitRecovery`，扫描内部分派到独立 W2W/A2A 恢复函数；A2A 只从持久 child Run/output/wait 事实结算终态、超时和漏失的精确代数 resume outbox，timeout 先提交 schema-1 tool result，再 best-effort 通知 child 取消，不伪造 child 终态或输出。ready receipt 在恢复修补和父 Runner 消费前都重验完整身份及 child 规范化 output，即使 resume outbox 已存在也不能绕过；timeout 还必须证明 `deadline_at <= settled_at`。矛盾记录会 fail closed，并一次关闭失败父 Run 的全部 active waits，避免有界扫描被毒化记录占满。最终五文件组合回归为 159 passed、1 skipped、5 warnings；跳过的是需要 PostgreSQL 行锁的三方并发测试，SQLite 结果不替代生产 PostgreSQL 验证。

## 快速启动

```bash
# Thor + Commerce + 基础设施
cp .env.example .env
docker compose up -d

# 仅 Thor
cp thor/.env.example .env
docker compose -f docker-compose.thor.yml up -d

# Commerce 进程（仍依赖已初始化的平台身份库和分析仓库）
cp MAPstore/.env.example .env
# 先填写 .env 的身份库、Doris、对象存储和认证配置；不可直接使用空模板启动。
npm --prefix MAPstore/webfront ci
npm --prefix MAPstore/webfront run build
docker compose -f docker-compose.shop.yml config --quiet
docker compose -f docker-compose.shop.yml up -d --build
```

Commerce Compose 提供 `127.0.0.1:8000` 的身份/HTTP 网关入口，不启动 Agent worker；Catalog/Support、Order/ERP 服务等待各自 schema 门禁成功后启动。平台身份库必须由其独立发布流程预先初始化，Commerce 不执行全局 Platform/Agent 迁移。该组合使用已配置的 Doris，不再引用不存在的本地 `doris-fe`。

Kubernetes 的 `shop/api:80` 通过身份代理转发到 `thor/api:80`；`/v1/shop/saved-searches`、`/v1/shop/catalog-admin`、`/v1/erp/content-governance` 明确路由到 Catalog。部署前仍须配置共享 JWT/Redis/内部令牌、可信主机、网络策略和 Ingress 的 `/internal` 拒绝规则。

Commerce 前端开发：

```bash
cd MAPstore/webfront
npm ci
npm run dev:erp
npm run dev:shopfront
```

## 验证入口

```bash
cd MAPstore/webfront
npm run typecheck
npm run build
npm run verify:development -- --output /absolute/path/frontend-evidence.json
```

前端需 Node.js 22.12+，测试依赖和锁文件随仓库提供。`verify:development -- --build-dir /absolute/path/build-output` 可将本轮构建隔离到指定目录，并对该目录执行生产 mock 禁用检查；正式镜像使用 `MAPstore/static`，发布前需正常执行 `npm run build`。发布门禁 `thor/scripts/shop_release_gate.sh` 纳入管理路由、报价快照、退款、部署契约和 Commerce 类型检查；生产凭据与真实交付证据要求仍然保留。

后端测试位于 `backend/tests/`；迁移和发布校验脚本位于 `thor/scripts/`。运行测试前请按相应应用 README 配置数据库、内部服务 URL 和支付/物流等外部凭据。

## 约束

- 不将 Commerce 业务逻辑重新放回 Thor，也不让 Commerce 直接写 Thor 或其他 Commerce 服务的业务库。
- 任何代码、配置、测试、迁移或部署变更必须同步更新本 README；可同时同步相应应用 README。
- 生产配置中的密钥只通过环境变量或受管密钥提供，不能提交到仓库。
