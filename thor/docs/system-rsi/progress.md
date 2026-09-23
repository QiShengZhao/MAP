# 文档编写与校验记录

## 2026-09-22：A2A 实施 Task 1

- 在已存在的隔离 worktree `codex/thor-m2-a2a-design` 上按 subagent-driven-development 执行，未在 main 直接开发。
- 基线测试首次因根目录未发现 `thor/pytest.ini` 而让 pytest-asyncio 使用 strict mode，出现 6 个 async fixture setup errors；加 `--asyncio-mode=auto` 后 `test_statemachine.py` 8/8 通过，确认是测试入口配置而非产品失败。后续红绿测试均显式使用该参数。
- TDD RED 首轮为 27 failed/37 passed，失败来自缺失 0214、Run 字段/枚举、设置、状态转换和配额状态；后续审查发现的 adversarial shape、大小写、额外约束、类型、schema shadow、ownership、数据保留和默认值尾随 SQL 都先新增失败测试再修复。
- 实现提交 `926abaa`：新增 0214、`waiting_children`、Run execution mode/generation/payload、正整数委派配置、活动配额、迁移/T17 gate 和 README 状态。运行时 delegation/checkpoint 尚未实现。
- 规格审查经过四轮修复后通过；代码质量审查修复 PostgreSQL `runs.status` enum OID/schema 绑定、全限定 DDL、精确物理类型、全旧状态数据保留、upgrade re-entry ownership、状态顺序和 scalar default full-match，终审无 Critical/Important/Minor 问题。
- 主会话最终复验：`python3 thor/scripts/check_alembic_revisions.py` 报单一 head 0214、206 个迁移；Task 1 五文件套件 101 passed、3 个依赖弃用告警；`git diff --check` 与 post-commit check 通过，工作树 clean。
- 完整 PostgreSQL T17 已实际尝试，但 `127.0.0.1:55439` connection refused，Docker 已安装但 daemon 不可用；没有宣称 PostgreSQL 实库 rehearsal 通过，该证据留到 Task 12/可用基础设施后补齐。

## 2026-09-22：A2A 规格批准与实施规划

- 用户明确回复“批准规格”，A2A durable delegation 的实现级设计已通过审阅门禁。
- 已开始使用 writing-plans 将规格展开为测试先行、短步骤、频繁提交的实施计划；本阶段不修改运行时代码。
- 首次同步规划文件时因 `findings.md` 标题匹配错误导致 `apply_patch` 原子失败；核对真实标题后重新应用，无部分写入。
- 一次聚焦测试检索包含不存在的 `backend/tests/test_api.py`，`rg` 报该路径缺失但继续返回其他测试命中；后续改用真实测试文件，不重复查询该路径。
- 本机没有 `python` 命令，模型元数据探查首次返回 127；后续统一使用仓库现有 `python3`/虚拟环境解释器，不重复该命令。
- 根工作区 `.venv` 的解释器无法导入当前源码（不支持 `str | None`，显示为旧 Python）；该探查仅用于元数据确认，已停止，不把它当作测试环境。另一次文档检索包含不存在的 `thor/docs/system-rsi/architecture.md`，后续先以 `rg --files` 解析真实文件名。
- 计划继续限定在 Thor，且保持 `ask_agent_*` 独立 child Run 与 `transfer_to_*` 同 Run handoff 的产品语义。
- 第一次写入完整实施计划的单个大补丁因 Markdown 命令块中一行缺少补丁前缀而被 `apply_patch` 原子拒绝；未生成半文件。随后按任务分段写入并重新校验。
- 已完成 `plans/2026-09-22-m2-a2a-durable-delegation.md`：12 个测试先行任务依次覆盖 0214、checkpoint schema 4、HTTP/WS 根执行、Run outbox、run→run wait、委派事务、child 隔离、原工具批次恢复、派发代数、取消/超时/恢复、端到端兼容和发布门禁。
- 计划自审纠正了两个实现路径假设：Settings 实际在 `thor_platform/config.py`；迁移文件沿用日期前缀 `20260922_0214_agent_delegation_runtime.py`。同时把配额与配置回归固定到明确测试文件。
- 最终静态自审通过：Task 1–12 连续，实施计划 1,032 行、78 个代码围栏闭合；6 份相关 Markdown 的本地链接均存在；48 个既有代码/测试路径可解析，9 个新增路径均在文件图中声明；批准规格关键术语无缺失；占位符、尾随空白和 `git diff --check` 均无诊断。
- 首次最终范围脚本使用 zsh 标量承接多行 `git status`，因 zsh 默认不做 sh 风格分词而把全部路径误报成一个越界路径；文件本身没有越界。最终验证改用 Python 逐行解析状态，避免 shell 分词歧义。
- 本阶段没有修改运行时代码、测试、迁移或配置，也没有运行后端测试；完成的是已批准规格的可执行开发计划，不代表 A2A 已实现。

## 2026-09-20

- 已核对用户讨论共识、Thor README、前端 workspace 配置与三个入口。
- 已核对前序读取的调用、记忆、轨迹、血缘和 Workflow RSI 代码。
- 已建立文档编写计划和依据记录。
- 已形成开发总纲、前端承接规格和 M0–M7 开发/验收路线，并在 Thor README 增加入口。
- 用户确认原型为 `thor/webfront` 后，已补齐客户端/控制台逐页源码映射和未挂载 Thor 页面复用边界；不再将原型路径列为缺失输入。
- 本轮尚未实施业务功能，也未执行部署或端到端运行验证。

## 文档校验结果

- `git diff --check`：通过，无已跟踪修改的空白错误。
- 对六个新增 Markdown 文件分别执行 `git diff --no-index --check /dev/null <文件>`：无空白诊断。该模式的返回码 1 表示存在新增差异，不等同于校验失败。
- Node 内联只读检查：七个 Markdown 文件、56 个本地文档/源码链接目标全部存在；代码围栏闭合；错误数 0。
- 编号检查：R01–R08、F01–F08、UI01–UI12、A01–A19 和 M0–M7 定义完整、无重复，文内引用无越界编号。
- 内容复核：四类调用均进入综合验收链；候选生命周期与发布/采用事实分开；结果观测与方法评价分开；原型已确认，不再要求用户提供其他设计稿。
- `git status --short`、`git ls-files --others --exclude-standard`：变更仅为 `thor/README.md` 和本目录六份文档，未修改运行时、测试、配置或前端源码，未提交或推送。

## 未运行的验证

后端测试、前端 typecheck/build、服务集成、浏览器截图/交互和生产验收均未运行。本次只有文档变更，以上文档检查不能作为任何目标功能已实现的证据。

## 后续规格轮：前端第一批标准化

- 用户确认产品方向后开始细化主对话页和记忆页，未改页面源码。
- 已核对用户 API、审批 API 的不同归属、Composer 草稿行为和 client 当前命令。
- 设计将拆成现有接口可信化与后端就绪后接线两层，不用本地虚拟任务/方法记录伪装已实现。
- 该规格编写后发生产品边界修正，最终校验见下文；前述七文件/56 链接为上一轮记录，不当作新增规格的校验结果。

## 用户反馈修订轮

- 撤回按用户等级区分体验的假设；同步修正 Thor README、开发总纲、前端映射、路线及 V1 规格。
- 明确统一 Thor 交互主体、六个关联视图、实际资源/动作鉴权，以及现有三个应用作为工程边界而非人群分类。
- 补充跨视图上下文、群成员直接回应、记忆跨任务检索与来源、任务进展不抢焦点的设计；验收扩展到 S01–S20。
- 本轮仅修改文档，未改前端或后端源码。

### 修订校验结果

- `git diff --check` 与七份新增文档的 `git diff --no-index --check /dev/null <文件>`：无空白诊断。
- Node 只读校验：共八份 Markdown、67 个本地链接，目标全部存在，代码围栏闭合，错误数 0。
- R/F/UI/A 编号与 M0–M7 均保持完整；新规格 S01–S20 无缺失和重复。
- 文档文字检查：已移除此前未经确认的使用者分类标签，并人工核对未残留按等级拆分治理/执行体验的建议；现有鉴权事实仍保留。
- 修改范围保持为 `thor/README.md` 与本目录七份文档。未实施前端、后端、测试或配置变更，未提交/推送。
- 详细规格供用户审阅；浏览器视觉/交互、前后端类型/构建/集成和 S 场景测试均未执行。

## Skill / MCP / Harness 文档整合轮

- 用户在讨论后确认将方案融入文档；本轮不实现代码、不安装 DeepSeek Harness，也不执行服务调用。
- 使用 brainstorming 承接已讨论方案，使用 planning-with-files 记录整合，完成前执行文档范围的 verification-before-completion。
- 接入专题、总纲、前端映射、标准化规格及交付路线已整合；本轮校验结果见下文。
- 已新增 `skill-mcp-harness.md`，覆盖接入取舍、源码差距、状态权威、方法包/依赖锁、受管双向 MCP、动态能力装配、执行证据与 RSI、前端及专项验收。
- 已同步总纲 R09/F07 关联、前端 UI13–UI16、路线 A20–A25/K01–K18 与 M0–M7；V1-A 仍仅两页现有接口可信化，不含安装向导/连接服务实现。
- 已复核 McpPage 当前未挂载到 console App；文档保留可复用源码与真实入口的区别。

### 接入整合校验结果

- `git diff --check` 与八份新增文档各自的 `git diff --no-index --check /dev/null <文件>`：无空白诊断。
- Node 内联只读检查：九份 Markdown、93 个本地链接目标均存在，代码围栏闭合、文件有结尾换行，错误数 0。
- 编号定义完整且无重复：R01–R09、F01–F08、UI01–UI16、A01–A25、S01–S20、K01–K18；文内编号引用无越界，M0–M7 保持完整。
- A20–A25 覆盖全部 K01–K18，未把专项要求写成已通过测试；本轮未运行这些验收、类型/构建、浏览器或真实 MCP 连接验证。
- 人工自审确认：安装/授权/绑定/加载/执行分开；历史事实与新版本分开；撤权优先于旧依赖锁；MCP 入站不另设状态权威；合法子调用与重复根任务提交区分；未新增用户等级或扩大 V1-A 实施范围。

## 2026-09-21：M0 调用身份账本实施（进行中）

- 已新增迁移 0211：创建 ExecutionInvocation，向 Run 和 WorkflowRun 添加可空 invocation_id，并建立根/父/本地执行唯一性索引及种类约束。
- 新建本地 Agent Run 和 WorkflowRun 现在在各自的创建事务中绑定根 Invocation。Agent 记录解析出的 AgentDef 身份和规范化定义摘要；Workflow 记录定义摘要与触发来源。Run 和 WorkflowRun 仍是状态权威。
- 已实现 InvocationService 的 create_root 和 create_child。子记录只接受同一租户、且调用方执行类型与 ID 精确匹配的父记录，并继承根、应用、环境和 task_revision，不能由调用方覆盖。
- 已完成的定向证据：核心 M0 测试 6 passed；迁移静态/链测试与 Agent→Workflow 回归 16 passed；编译修改模块无诊断；迁移 revision 扫描报告单一 head 0211、共 203 个迁移；git diff --check 无空白诊断。
- 全量历史迁移测试尚未通过：SQLite 在既有 0203_marketplace_identity_link_governance 迁移的 ALTER COLUMN DROP DEFAULT 处失败，执行未到达 0211。该问题属于历史迁移兼容性，未在本次 Thor 身份账本范围内修改。
- 已尝试的相邻既有 Runner 信号套件在 8 个用例点后停留在 asyncio/SQLite 清理阶段、未输出 pytest 汇总；进程随后自行退出。它不能作为通过证据，且该清理现象未归因到本次改动。当时 M2 尚未开始；后续 W2W 谱系与 dispatch outbox 进展见下文。

## 2026-09-21：M2 第一条 W2W Invocation 谱系边（部分实现）

- WorkflowEngine.start 现接受全有或全无的 parent_invocation_id、parent_execution_kind、parent_execution_id；部分父契约在 WorkflowRun 创建前 fail-closed。
- Workflow 节点和 on_complete 联动会向子 WorkflowRun 传递父 Invocation 和精确父执行事实。子记录保存父 ID、共享根 ID、继承应用/环境/task_revision，并记录 workflow-node 或 workflow-on-complete 调用点；异步子流程同样有此谱系。
- 根因排查发现：父引擎 session 在开启独立子 session 前持有未提交节点/事件写入，会触发 SQLite 单写者锁等待。现在先在 engine lock 中提交父节点已开始边界，再创建子运行；这不是原子 outbox，崩溃窗口和可靠恢复仍待实现。
- 聚焦 W2W 验证 6 passed，覆盖部分父契约拒绝、同步/异步子流程、失败传播、on_complete 以及深度限制。pytest 结束时仍出现 aiosqlite 非 checked-in 连接的 SAWarning；断言通过但该测试环境清理告警尚未修复。
- 本节完成时 M2 只含 W2W 谱系传播；后续已补 dispatch outbox，但等待记录/结果恢复、取消、根预算、A2A、W2A、A2W、经历记忆和前端拓扑仍未实现。
- M0 根账本、W2W 谱系和 Agent→Workflow/迁移门禁的最终定向证据分别为 6 passed、6 passed、16 passed；修改模块编译无诊断，迁移扫描仍为单一 head 0211（203 个迁移），git diff --check 无空白诊断。将三组合并运行时输出在第 9 个用例后由执行器中断，未以该不完整流取代上述各自完整结果。

## 2026-09-21：M2 W2W dispatch outbox（定向实现完成）

- 已新增 0212 schema、ExecutionDispatchOutbox 模型和 WorkflowRun producer：执行、Invocation、节点记录及 pending dispatch intent 在同一事务提交；提交后 relay 才调用 Redis Queue。
- relay 使用 SQLite `BEGIN IMMEDIATE` 或 PostgreSQL `FOR UPDATE SKIP LOCKED` 领取短租约；Redis 异常只保存 `queue_unavailable:<diagnostic_id>`，执行退避重试并在达到上限后转为 dead。过期 dispatching 租约可回收，Redis 已有 marker 视为已投递。
- 新增独立 tick job，每轮有界 drain 32 条；job 内部吸收单轮异常，不阻断同一轮后续 scheduler job。0212 已加入 T17 的 head/parent、schema/索引/唯一约束和 0211↔0212 round-trip 契约；本次只执行了静态门禁，本机隔离 PostgreSQL `127.0.0.1:55439` 连接被拒绝，因此未执行全量 T17 排练。
- 完整定向证据：outbox/0212/迁移扫描/scheduler 23 passed；W2W 拆分回归 4 passed + 4 passed；M0 核心 6 passed（含 ORM/Alembic 索引一致性）；Agent→Workflow 7 passed；Workflow API 2 passed。同步子流程组仍出现既有 aiosqlite 非 checked-in connection SAWarning，但有完整 pytest 汇总和通过退出码。
- 修改模块 `compileall` 通过；revision scanner 报告单一 head 0212、共 204 个迁移；已跟踪与 13 个未跟踪文件的 whitespace 检查均无诊断。测试虚拟环境未安装 `ruff`，因此本批次没有 lint 通过声明。
- 该切片只保证 WorkflowRun 的投递意图持久化与可补投，不保证 handler exactly-once，不包含 durable wait、父级结果恢复、根预算、跨类型取消或完整 M2。完整历史 SQLite 迁移仍在既有 0203 `ALTER COLUMN DROP DEFAULT` 处失败。

## 2026-09-21：M2 W2W 持久等待设计冻结

- 新隔离工作树从已推送的 `main@4e074f0` 创建；未复用或修改已有的脏工作树。
- 实现级设计选择 ExecutionWait + 恢复代数，不延续父 Worker 内轮询，也不新建独立编排器。
- 已明确子调用事务、父挂起、子先完成、重复完成、漏唤醒、超时和旧代数消息的处理边界；详细设计与 TDD 计划位于 `plans/2026-09-21-m2-w2w-durable-wait-*.md`。
- 当前仅完成设计冻结，0213、运行时代码与测试尚未开始，不能作为 durable wait 已实现的证据。

## 2026-09-21：M2 W2W 持久等待与结果恢复（定向切片）

- 新增迁移 0213 与 PLATFORM-owned `ExecutionWait`；WorkflowRun、dispatch outbox 和 Redis marker 贯通恢复代数。同步 W2W 节点不再在父 Worker 内轮询，而是保存 `waiting` / `waiting_children` 后释放执行槽位。
- 子 WorkflowRun、子 Invocation、首次 dispatch intent 与 wait 在同一子事务写入；子终态结果只从 `pending` 结算一次。父恢复消费原节点 wait，不重复创建子流程；失败、取消和超时继续走原节点失败路径。
- scheduler 会有界补偿终态子流程、到期 wait、父登记崩溃和漏建恢复 intent。PostgreSQL 路径统一采用父 WorkflowRun 后 wait-id 的锁序；Redis 恢复投递以 Lua 原子检查执行锁/marker/stream，锁竞争消息不 ACK 并由常驻 PEL 回收循环重试。
- Worker 完成消息时以 Lua 原子执行 ACK、XDEL 和代数 marker 删除，不再通过 MAXLEN 裁剪可能仍在 PEL 的消息。scheduler 还会筛选仍处于精确可投递状态的 WorkflowRun，把 marker 丢失的 dispatched outbox 重新置为 pending；终态和已被新代数取代的行不会重放。
- 系统恢复和手工恢复已分离：正代数只接受 `waiting_children` 的精确代数，generation 0 只有带显式 `manual_resume` 的 `queued` 管理员恢复可以执行，其他消息返回 `stale`。
- 独立评审发现并已修复：恢复投递锁竞态、waiting 与可恢复 sibling failure 混合批次污染、共享 AsyncSession 并发 flush、T17 0212 误按 0213 断言、generation 列/唯一键后继校验不足、scanner wait-first 潜在死锁、Redis Stream 盲裁剪和 generation 0 恢复绕过。
- fresh 验证：wait/outbox/queue/迁移/单 head 核心组 63 passed；Workflow 全量 48 passed；Agent 节点、map/reduce、saga、Invocation 与 Agent→Workflow 相邻兼容组 52 passed。修改模块 `compileall`、迁移扫描（单一 head 0213，共 205 个迁移）和 `git diff --check` 均通过。
- 本机 PostgreSQL T17 被显式执行并 fail closed：在确认 head 0213、parent 0212、205 个迁移后，连接 `127.0.0.1:55439/postgres` 被拒绝，因此没有 PostgreSQL 实库升级/回退通过声明。测试仍报告既有 Pydantic/Starlette deprecation 和一个 aiosqlite 非 checked-in connection 警告。
- 本切片不是完整 M2：A2A、W2A、A2W、根预算、跨类型取消/等待环和稳定公共 Workflow 输出 Schema 仍待后续；前端拓扑、经历记忆与全体系 RSI 属于 M3–M7。

## 2026-09-21：M2 Agent→Agent 设计探索（进行中）

- 2026-09-22 用户确认方案 A：只把 agent-as-tool delegation 升级为独立 child Run，handoff 保持同一 Run。已形成书面规格 `plans/2026-09-22-m2-a2a-durable-delegation-design.md`；规格待用户审阅，本轮没有运行时代码或测试通过声明。
- 已按路线开始核对下一条 A2A 调用边；本轮只读检查确认 `ask_agent_*` 仍是父 Runner 内联循环，而 `transfer_to_*` 是同一 Run 内主导权切换，两者语义不能混合。
- 初步建议把 agent-as-tool delegation 升级为独立 Agent Run + child Invocation + durable wait/result/resume；handoff 保持同一 Run。父 checkpoint 必须保存原 tool_call，子 Run 使用隔离的委派输入/输出模式，不向主会话提前写普通 assistant 消息。
- 仍需冻结 A2A 切片是否仅覆盖 delegation，随后形成实现级设计和 TDD 计划；本节没有实现代码、迁移或通过声明。
- W2W 切片已以 `946dd8d`、`6f9c404` 和格式修正 `25bbca3` 推送到 `origin/main`；合并后 163 项相关回归、compileall、单 head 0213/205 迁移检查通过。A2A 设计从该主干创建隔离分支 `codex/thor-m2-a2a-design`。
- 补充恢复约束：一次模型响应的串行 tool-call 批次可能在委派前后仍有普通调用，父 checkpoint 必须保存整批调用和游标；恢复只回填原调用结果并继续，不能重新推理一次。A2A 正代数恢复还必须与现有 generation-0 暂停恢复兼容。
- 当前仅补充设计依据，没有修改 Runner、Run schema、迁移或测试；等待确认“只持久化 delegation、handoff 保持同一 Run”后再形成正式设计文档。
- 书面规格自审通过：1–17 节连续，5 份变更 Markdown 的本地链接与代码围栏有效，无 TBD/TODO/FIXME/“待定”占位符；批准边界、多工具断点、代数栅栏、HTTP/WS 根 Invocation、超时非伪终态和不修改 Commerce 等必备不变量均存在。`git diff --check` 与新增文件独立 whitespace 检查无诊断。本轮为文档设计，未运行后端测试，不能据此宣称 A2A 已实现。

## 2026-09-22：M2 A2A Task 2 checkpoint schema 4（定向切片完成）

- 提交 `d31b2cff` 将 Run checkpoint 升级为 schema 4；schema-1 `pending_tool_batch` 保存 assistant tool-call 消息、顺序调用、逐调用结果、游标和证据，schema 1–3 恢复保持兼容且不会伪造待执行批次。
- 最后一个调用完成时，checkpoint 在同一持久边界清除 pending、把精确 tool result 只写入 history 一次，并保存版本化 `completed_tool_batch_receipt`；回执只为 Task 8 后续消费提供耐久事实，本切片没有接通 `ask_agent_*`、child Run 或等待恢复。
- checkpoint 更新采用租户、Run 和预期版本 CAS；并发新建冲突 fail closed。对象存储 key 增加唯一 writer 后缀，避免竞争写者覆盖。直接 save/load 会统一校验批次 turn 与外层 checkpoint turn。
- `commit=False` 返回 detached candidate，不提前改变调用者 checkpoint 或 Runner；默认路径在 SessionDiscipline lock 内完成持久提交和内存发布，外部事务必须显式在提交后发布。Runner 单调跟踪 checkpoint version，拒绝过期及同版本冲突发布。
- 独立规格复审和最终质量复审均通过。主代理在最终 HEAD 独立运行：`test_runner_tool_cache.py` + `test_pause_resume_e2e.py` 为 101 passed、4 warnings；Runner/session/roadmap 邻接组为 32 passed、4 warnings；`git diff --check` 与修改模块 compileall 通过。
- 并发数据库证据基于测试 SQLite，对象存储证据使用本地模拟；生产 PostgreSQL/S3、Task 8 回执消费及完整 A2A 生命周期仍未验证或实现，不能据此宣称 A2A 已完成。

## 2026-09-22：M2 A2A Task 3 根 Run 创建收敛（定向切片完成）

- 提交 `fd630c2` 新增共享 root creation 服务；HTTP `/v1/messages` 和 WebSocket `message.create` 都在同一平台事务中创建 interactive Run、根 ExecutionInvocation 和输入 Message，Message 绑定精确 run_id，提交成功后才按精确 workspace/application 入队。
- 应用注册在任何平台 Session 变更前通过 AGENT_CONTROL 租户会话按 application/tenant/environment 查询，只接受 active；未注册、跨租户、错环境、inactive/retired 均返回不泄露存在性的错误，且不创建记录、不入队。
- AgentDef 根身份哈希与 Runner 实际执行都按 tenant/application 加载，避免不同应用的同名 Agent 串用；旧调用者未传 application_id 时仍保留租户级兼容路径。
- 已有 Session 复用额外要求 user、tenant、workspace 和 application 全部匹配；其他工作区成员的 Session 在 HTTP/WS 均以不透明 `session not found` 拒绝，不再产生 500 或断开命令循环。
- 规格与最终质量复审均通过。主代理验证：Task 3/Invocation 21 passed、4 warnings；Task 2 Runner/checkpoint 101 passed、4 warnings；Runner/session/roadmap 邻接 32 passed、4 warnings；修改模块 compileall 和 `git diff --check` 通过。
- 分库证据来自独立 PLATFORM/AGENT_CONTROL SQLite 文件；生产 PostgreSQL、Redis 入队、应用状态跨库竞态和完整 A2A 委派仍未做生产验证。scheduler 恢复时的精确 workspace/application 重建属于 Task 4。

## 2026-09-22：M2 A2A Task 4 Run durable dispatch（定向切片完成）

- Run producer 在调用者事务中验证 tenant、Invocation、application、Session workspace、恢复模式和代数；root HTTP/WS 创建现将 Run、Invocation、Message 与 generation-0 intent 原子提交，提交后 relay 失败不反转已成功的创建响应。
- relay、lost-delivery rearm、paused manual resume 与 legacy scanner 都使用精确身份；SQL 在 `LIMIT` 前排除任何 outbox-backed Run，Redis marker/ACK 只清理当前 kind/id/generation/mode entry，旧 PEL 消息不能删除新补投 marker。
- 投递重试耗尽只条件更新仍匹配的 queued generation-0 或 waiting_children 正代数 Run，并在同一事务写唯一、脱敏的 `run.failed`。WebSocket 与 SSE 在 Pub/Sub 空窗时按租户从 RunEvent 补偿终态通知。
- Worker 的 Runner discipline 在每次 commit 前以锁 token 续租，失锁即 rollback/取消；ACK 前再做最终 token 校验。Runner.emit 只持久化并缓冲事件，真实带锁提交成功后才 best-effort 发布 Redis/Kafka，避免回滚事务产生幽灵终态。
- TDD 证据包含明确 RED：root 入口 6 failures；锁/事件/状态机质量用例 5 failures；SSE 丢事件 1 failure；幽灵事件 2 failures。修复后的最终核心套件为 140 passed、4 warnings；Runner/事件兼容组为 67 passed、6 warnings；修改模块 py_compile、`git diff --check` 通过，最终独立复审 Ready: Yes。
- 这些证据来自本地 SQLite 与模拟 Redis；Task 5 run→run wait、child Run 创建、Runner delegation 隔离、批次恢复、跨类型取消/预算和生产 PostgreSQL/Redis 验证仍未完成。

## 2026-09-22：M2 A2A Task 5 run→run wait 代数（定向切片完成）

- 在既有 `ExecutionWait` 上增加独立的 Agent Run 父子等待协议，没有建立第二套等待状态机；service 只 flush、不替调用者提交事务。
- `create_run_wait` 按 tenant+ID 重新读取父子 Run 与双方 Invocation，拒绝数据库中不存在的 phantom 对象、非 Agent 目标、跨 Session/User/Application、非 delegation 模式、错误 root/parent/callsite 和非正恢复代数。相同 tool call 的幂等重试复用原 wait，并保留首次 deadline。
- completed/failed/cancelled 子结果只结算一次，规范化为稳定 schema-1 公共载荷并剥离额外 trace/stack；完全相同重放为空操作，冲突改写 fail closed。父 Run 只有在 `waiting_children` 与 wait 正代数精确相等时才创建唯一 resume outbox。
- 超时把 wait 结算为 `ready/timed_out`，保留 child Run 的真实状态和输出，并把 child ID 作为外层事务提交后的取消信号；迟到终态不会覆盖超时结果。PostgreSQL mutation 统一先锁父 Run、再按 ID 锁 active waits。
- TDD 明确记录初始 11 failures、身份边界追加 3 failures、deadline/结果净化追加 2 failures，以及持久对象解析/非 Agent 追加 3 failures。最终 `backend/tests/test_execution_waits.py` 为 30 passed、2 warnings；与 Workflow/W2W 相邻套件合并运行 95 passed、5 warnings。修改模块 py_compile（隔离 pycache）与 `git diff --check` 通过。
- 本任务只提供 wait/result/timeout 原语；Task 6 的 child Run 原子创建、Task 7 的 Runner 委派隔离和 Task 8 的批次恢复尚未接线，不宣称完整 A2A 可用或已部署。

## 2026-09-22：M2 A2A Task 6 原子 delegation start（定向切片完成）

- Agent Registry 增加精确查询，未知名称不再经默认 Agent fallback；委派 target 必须存在于 tenant/application Registry、启用、`as_tool` 且出现在当前暴露集合。
- Invocation 深度函数逐级按 tenant+ID 读取父链，根为 depth 0，检测缺失父项、跨租户断链、root 不一致、环和遍历上限。父深度达到配置上限时，在创建任何 child 事实前拒绝。
- `AgentDelegationService.start` 锁定 parent Run，验证 Session/workspace/user/application 与父 Invocation，然后在同一事务创建 schema-1 delegation child Run、child Invocation、run wait、generation-0 outbox 和 schema-4 父 pending batch，并推进父 generation 与 `waiting_children`。
- 重试按 `agent-tool:<tool_call_id>` 查找持久 child Invocation；相同 target 与规范化 question 复用 child/wait/outbox，target/question/turn/caller 或持久图漂移 fail closed。handoff 后当前 caller 可在同一 Run 委派，不要求等于根 Invocation 的初始 Agent。
- 事务注入覆盖 child Run、Invocation、wait、outbox、checkpoint 和 parent transition，取消路径执行 shielded rollback；另以独立事务证明 commit 前看不到 child outbox，并验证 SQLite 并发相同 callsite 收敛为一个 child。assistant 批次逐项核对 ID/name/args，幂等重试完整校验 parent lineage、child、Invocation、wait、outbox 与 schema-4 checkpoint 持久图。专项最终为 33 passed、2 warnings；专项与 Invocation 最终组合为 35 passed、4 warnings；更广的 root Run/Invocation/wait 相邻套件在最后一项 lineage 用例加入前合并运行 88 passed、4 warnings。修改模块 py_compile 与 `git diff --check` 通过，最终独立复审 Ready: Yes。
- 当前只完成可调用服务；Task 7–8 尚未让 Runner 使用它、执行隔离 child 或消费恢复批次，不宣称 `ask_agent_*` 的线上行为已经改变。

## 2026-09-22：M2 A2A Task 7 delegation child 隔离执行（定向切片完成）

- Runner 对 delegation input 执行精确 schema-1 校验，固定服务端 `max_turns=8`；history 只由 target instructions 和结构化 question 构成，不查询 Session Message、summary、memory 或 Skill。
- delegation target 每次从当前 tenant/application Agent Registry exact lookup，禁用/删除后 fail closed，不回退默认 Agent；child `agent_config` 必须仍是创建事务写入的精确单键 target，拒绝 paradigm 注入绕过固定八轮 REACT 语义。Policy、工具、审批、沙箱、配额和每 Run UsageMeter 继续走现有执行路径，运行时绑定解析失败也会进入结构化 child failure 并结算 wait。
- completed/failed/cancelled 统一锁定 child Run，首次写不可变公共 output，再在同一事务结算 run wait、创建精确 parent resume outbox并写安全事件；重复矛盾终态拒绝。失败/取消只保存稳定 code 与通用脱敏 message。
- child completion 不创建 Message，不更新 Session summary，不捕获 memory candidate；timed-out/cancelled wait 和非精确父状态不会被迟到 child 复活。
- 新增专项 13 passed、2 warnings；与 Runner memory/session discipline/signal events/evidence 合并回归 43 passed、4 warnings；修改模块 `py_compile` 与 `git diff --check` 通过。最终独立复审 Critical 0、Important 0，Ready: Yes。
- 本任务尚未替换父 Runner 的 `_run_sub_agent`；Task 8 负责 durable start、WAITING 返回和 exact batch resume，当前仍不能声明完整 A2A 已可用。

## 2026-09-23：M2 A2A Task 8 父 tool batch 精确挂起/恢复（定向切片完成）

- 父 Runner 对含 `ask_agent_*` 的模型响应先保存完整有序批次；普通工具和 `transfer_to_*` 保持原路径并逐项持久推进，delegation 调用 `AgentDelegationService.start` 后立即返回非终态 `WAITING`，不会执行后续调用或再次请求模型。
- 恢复路径只消费与父 Run、原 `tool_call_id`、当前正 generation 精确匹配的 ready wait。child completed/failed/cancelled/timed_out 公共结果均写回原 tool result；wait 消费、cursor/checkpoint 推进与安全 resumed/result 事件在同一事务提交。
- pending wait 重放保持 WAITING，不创建重复 child；已完成普通工具和 handoff 不重复。整个保存批次结束并消费 `completed_tool_batch_receipt` 后，Runner 才允许下一次模型调用。
- 系统恢复拒绝错误代数和不匹配 batch；checkpoint 恢复不再把 `RunEvent.seq` 回退到早于数据库已提交事件的位置。wait 消费和 cursor 推进提交后若 Worker 崩溃，同 generation 重投可凭 consumed wait 与 checkpoint 中已完成原调用的证明从 `running` 继续。`WAITING` 保留 RunState、pending batch 和空 `finished_at`，并释放沙箱、刷新 UsageMeter。
- delegation 创建支持外部事务 owner：Runner 在 lease-guarded discipline 的锁内统一提交 child/wait/checkpoint、created/waiting 和兼容 start 事件，避免服务裸 commit 绕过 Worker fencing。恢复结果同时写安全 resumed/result 与脱敏兼容 end 事件。
- tool/handoff/delegation 的规范化 evidence 随 cursor 持久化；完成回执恢复为一次完整 turn evidence 后清除，并把下一次模型调用推进到原 turn + 1。
- TDD 覆盖普通工具→handoff→delegation→普通工具顺序、pending/ready 重启、四种 child 结果、exact generation、消费后崩溃重投、外部提交、下一 turn 耐久化和恢复 termination。最终专项与相邻组合回归为 169 passed、4 warnings；修改模块 py_compile 和 `git diff --check` 通过。
- Task 9 尚需把 generation、resume 与 manual-resume 事实完整贯通 Queue、Worker、scheduler 和管理员恢复入口；本地 Task 8 证据不代表端到端生产 A2A 已完成或部署。

## 2026-09-23：M2 A2A Task 9 Agent 派发代数栅栏（定向切片完成）

- RunQueue 和 durable outbox 在 Task 4 已实现 initial/manual/system 三态校验、mode+generation marker、claim-time tenant/workspace/application/Invocation 核对、旧代 stale 与同代 running PEL 接管；本任务复核后未建立第二套判断。
- 修复 Agent Worker 只把 `resume` 传给 Runner 的事实丢失：现在与 WorkflowRun 一样传递 `resume`、`manual_resume` 和 `dispatch_generation`，使 Task 8 的 exact system resume 与 generation-0 manual resume 能获得完整输入。
- Worker 仍在获取 Run 分布式锁后验证 durable delivery；锁竞争或 lease 丢失不 ACK，合法/明确 stale 才处理，释放执行锁后统一 relay outbox。管理员恢复继续只调用 tenant-scoped `_requeue_paused_run`，由它解析 Session/Invocation 与 workspace/application 并创建 durable manual intent。
- 新增三类 Run 消息参数传播和 Run 锁竞争回归；Queue 单套件 46 passed、2 warnings，Queue + pause/resume + dispatch outbox 组合为 174 passed、4 warnings。
- Task 10 尚未完成 waiting parent 取消、child 尽力取消、timeout 交付和 W2W/A2A 恢复扫描；没有生产部署声明。

## 2026-09-23：M2 A2A Task 10 持久取消与恢复扫描（定向切片完成）

- `POST /v1/runs/{run_id}/cancel` 对 `waiting_children` 父 Run 先调用 tenant-scoped cancellation service；服务按 parent Run→active waits(id) 加锁，重验 child Run/Invocation 与 session/user/application/delegation/generation 身份，在一个事务中把父 Run 与全部 active waits 标记 cancelled。路由提交后才发送父子 Redis cancel key；其他历史非等待状态仍保持 Redis cooperative cancel。
- cancelled wait 不再属于 settlement active set，晚到 child completion 不会创建父 resume outbox；重复取消幂等返回已核验 child ID，使提交后 Redis 信号失败可以重试，跨租户或矛盾 child 身份 fail closed。
- `ExecutionWaitRecovery` 保持一个 scheduler 扫描入口，但拆成 W2W 与 A2A 两个恢复函数。A2A 从持久 child Run/output/wait 判断终态、到期和 ready 漏 intent，复用 exact generation outbox 幂等键；timeout 先提交 schema-1 tool result，再 best-effort 发 child cancel，不伪造 child terminal/output。actionable 条件在 SQL `LIMIT` 前过滤；ready receipt 在恢复和 Runner 消费前都重验完整身份、child output 与 timeout deadline/settlement 次序，毒化记录会 fail closed 并一次关闭同一失败父 Run 的全部 active waits。
- TDD RED 为 7 failures，分别由缺少 cancellation service、Redis-only cancel 和 W2W-only recovery 触发；审查补充的消费绕过与提前 timeout 用例也先红后绿。最终 `test_agent_delegation_service.py`、`test_agent_delegation_e2e.py`、`test_execution_waits.py`、`test_agent_delegation_runner.py`、`test_workflow.py` 组合回归为 159 passed、1 skipped、5 warnings（736.34 秒），聚焦审查修复为 8 passed、2 warnings。skip 是只在 PostgreSQL 执行的 finalize/timeout/cancel 行锁并发用例，SQLite 不被当作行锁证据；相关 Python 文件 `py_compile`、`git diff --check` 与最终独立复审 Ready: Yes 均通过。
- 现有 scheduler job 已调用统一 `ExecutionWaitRecovery`，因此无需新建或复制第二个定时任务。Task 11–12 的完整生命周期、故障注入、兼容边界和 release gates 仍待完成；没有生产 PostgreSQL 或部署声明。

## 2026-09-23：M2 A2A Task 11 完整生命周期与兼容验收

- 验收从共享 root creation service 开始，真实经过 generation-0 outbox、Redis Stream、Worker 当前投递校验、父 Runner durable delegation、child 与 grandchild Worker 执行、exact-generation system resume，最终父 Run completed；没有通过直接改状态或调用私有终态方法绕过派发链。
- 在 child marker 与 Stream entry 同时丢失后，统一 rearm/relay 重发同一 generation；另模拟 child 完成后 Worker 未 relay，随后从 durable resume outbox 唤醒。相同 delegation start、child terminal settlement、terminal child initial delivery 和 completed parent resume 均重放，Message IDs、完整父 RunEvent 序列、模型调用次数、记忆副作用与 immutable child output 保持不变。
- 父 Session 预置 summary 与 memory secret；实际 child/grandchild 模型 history 只含目标 instructions 和结构化 question，child 执行不会创建可见 Message 或触发 summary/memory 更新。真实 researcher child 再委派 reviewer，Invocation root/parent/callsite 正确；`AGENT_DELEGATION_MAX_DEPTH=2` 允许两级并拒绝第三级。
- 父事件精确包含一次 `agent.delegation.created/waiting/resumed/result` 与兼容 `agent.tool.start/end`，payload 只含允许的 ID、target、generation、status 和脱敏占位。四种 child outcome、waiting-parent risk/policy quota、W2W、Agent→Workflow、Workflow Agent node 与同 Run handoff 由计划组合套件覆盖。
- 最终生命周期/兼容/配额组合为 105 passed、5 warnings（626.43 秒）；广泛 Agent 回归为 169 passed、4 warnings（556.91 秒）；聚焦审查修复 2 passed、4 warnings，最终独立复审 Critical 0、Important 0、Ready: Yes。证据基于本地 SQLite 与 fakeredis，不是生产 PostgreSQL/Redis 或部署验证；Task 12 release gates 尚待执行。

## 2026-09-23：M2 A2A Task 12 发布门禁与证据收口

- 静态迁移扫描报告单 head `0214`、206 个 revision；使用隔离 pycache 的 `compileall` 与 `git diff --check` 均通过。完整聚焦回归覆盖迁移、配置、配额、root 创建、delegation service/Runner/E2E、outbox、wait、queue、checkpoint、memory、事件、session discipline、状态机和 Agent/Workflow 兼容边界，结果为 563 passed、1 skipped、5 warnings（1934.81 秒）。skip 是计划中只在特定 PostgreSQL 行锁配置下执行的并发用例，不被当作通过证据。
- 首次真实 T17 回放在 0196 暴露 PostgreSQL 事务中毒：迁移用猜测的名称盲删不存在的唯一约束，虽然 Python 吞掉异常，事务仍为 aborted。0196 现按实际列集合识别历史 `(tenant_id, name)` 与目标 `(tenant_id, application_id, name)` 约束，只执行确定存在的 DDL，并使用 Alembic `create_unique_constraint`。独立本机 PostgreSQL 回归覆盖当前元数据 bootstrap 幂等，以及历史形态升级后再降级的精确往返，最终为 2 passed、2 warnings。
- T17 的 0214 畸形默认值负向夹具原先生成 12 字符结果，先被 `VARCHAR(11)` 拒绝而没有进入迁移校验；现改为可存储的 11 字符拼接表达式，仍证明完整表达式必须 fail closed。delegation 行保留夹具补齐 `workspaces.tenant_id` 所需的 tenant 前置事实，避免在迁移断言前触发外键错误。
- 最终代码在一次性本机 PostgreSQL 15 上重跑 T17，`gate_passed=true`、48 项检查无 failure；覆盖全链升级、三轮 custom-format dump/restore、固定版本升级/降级/重升级、0214 同名 schema 隔离、错误枚举绑定和畸形默认值拒绝、等待行降级拒绝、全部旧 Run 状态与代表性字段无损往返。门禁完成后临时数据库停止，不构成生产 PostgreSQL、Redis、S3 或部署验证。
- 分支范围按创建基线审计，没有 A2A 分支提交修改 Commerce；相对 `origin/main` 显示的 Commerce 差异来自分支创建后主线新增提交。Task 1–12 至此完成；A2W/W2A、根预算、完整跨类型取消/等待、稳定公共 Workflow 输出、经历记忆、动态团队、前端拓扑和系统级 RSI 发布仍属于后续路线。
