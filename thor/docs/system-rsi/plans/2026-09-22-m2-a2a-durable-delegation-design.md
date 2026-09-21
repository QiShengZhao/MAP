# M2 Agent→Agent 持久委派设计

**状态：** 方案 A 与书面规格已批准；运行时尚未实现

**确认日期：** 2026-09-22

**范围：** 只把 `ask_agent_*` delegation 升级为独立、可恢复的 Agent Run；`transfer_to_*` handoff 保持同一 Run。本切片不实现 W2A、A2W、根预算、动态群聊、经历记忆或前端拓扑。

## 1. 问题

当前 `ask_agent_*` 由 `Runner._run_sub_agent` 在父 Runner、父数据库 session 和父 UsageMeter 内执行另一段模型循环。它没有独立 Run、子 Invocation、队列投递、持久等待、状态查询或崩溃恢复；父 Worker 也会在子 Agent 整段执行期间一直被占用。

当前 `transfer_to_*` 则是在同一 Run 中替换 `current` Agent，表达对话主导权转移。handoff 不产生返回型子任务，不能为了统一实现而改造成 child Run。

父 Agent 的 checkpoint 发生在模型调用之前。模型返回 `ask_agent_*` 后，assistant tool-call 消息、已执行的同批工具结果和剩余调用只存在于内存；如果此时进程退出，恢复会重新请求模型，可能重复委派或重复执行同批普通工具。

## 2. 核心决策与不变量

保留 Run 为 Agent 执行状态权威，ExecutionInvocation 为不可变调用身份和谱系权威，ExecutionWait 为父子等待/结果交付事实，ExecutionDispatchOutbox 为数据库到 Redis 的派发意图。A2A 复用这四个对象，不建立另一套任务状态机。

- `ask_agent_*` 创建独立 child Run；`transfer_to_*` 继续在父 Run 内 handoff。
- child Run、child Invocation、wait、首次 outbox、父 checkpoint 和父等待状态在同一个 PLATFORM 数据库事务中提交。
- child Run 使用 `delegation` 执行模式，只读取结构化委派输入；不读取完整主会话、会话摘要或主会话记忆。
- delegation 完成不写普通用户可见 Message，不更新主会话摘要或记忆候选；结果只写 child Run 的结构化输出并交付给父 wait。
- 父 Run 恢复时回填原始 `tool_call_id`，继续原工具批次；不能重新请求模型生成委派决定。
- 首次派发固定 generation 0；系统子结果恢复使用正代数；显式暂停恢复仍使用 generation 0，三类消息必须有互斥栅栏。
- at-least-once 投递下允许重复消息，但同一调用点只能存在一个 child Invocation、一个 wait 和一个不可改写的终态结果。

## 3. 迁移 0214 与数据模型

### 3.1 Run

迁移 0214 为 Run 增加：

```text
dispatch_generation integer not null default 0
execution_mode      interactive | delegation, default interactive
input_payload       JSON not null default {}
output_payload      JSON not null default {}
```

`RunStatus` 增加 `waiting_children`。状态机增加：

```text
running -> waiting_children
waiting_children -> queued | cancelled | failed
```

`waiting_children` 释放 Worker 槽位，但仍计入租户和 workspace 的活动执行/并发配额，防止通过大量等待父任务绕过配额。

本切片新增两个显式配置：`AGENT_DELEGATION_MAX_DEPTH=8` 与 `AGENT_DELEGATION_TIMEOUT_SECONDS=900`。前者与现有 Workflow 最大嵌套深度同量级；后者决定新 wait 的默认 deadline。两者必须为正整数，非法配置启动失败，不能静默回退。

不增加 `parent_run_id`：父子谱系由 ExecutionInvocation 表达，父等待关系由 ExecutionWait 表达。避免在 Run 上维护可能漂移的第二份父子关系。

### 3.2 PostgreSQL enum 与可回退性

PostgreSQL 的 `runs.status` 使用 `runstatus` enum。升级必须显式加入 `waiting_children`，不能只修改 Python 枚举。降级在确认没有 `waiting_children` 行后，通过重建不含该值的临时 enum、转换列类型、删除旧 enum 并重命名临时 enum 完成；如果仍有等待态 Run，降级 fail closed。

SQLite 与 PostgreSQL 都要验证列类型、默认值、非空、execution_mode 约束和 enum/check 形态。0214 使用对象所有权 marker，已有同名但契约不完整的对象不得静默复用。

### 3.3 复用现有对象

- ExecutionWait 的 parent/child kind 已允许 `run`，无需新表。
- ExecutionDispatchOutbox 已有 `dispatch_generation` 和 `execution_kind=run`，只补 Run producer、workspace 解析和 Run 丢投补偿。
- ExecutionInvocation 继续保存父 Invocation、根 Invocation、目标 Agent 事实、调用点和定义摘要。

## 4. 委派输入与输出契约

child Run 的 `input_payload`：

```json
{
  "schema_version": 1,
  "question": "delegated task text",
  "caller": {
    "run_id": "parent-run-id",
    "tool_call_id": "original-tool-call-id",
    "agent_name": "caller-agent",
    "turn": 3
  },
  "max_turns": 8
}
```

child Run 的 `output_payload`：

```json
{
  "schema_version": 1,
  "status": "completed | failed | cancelled",
  "content": "public delegated result",
  "error": {
    "code": "stable_machine_code",
    "message": "sanitized diagnostic"
  }
}
```

成功时 `error` 为空对象；非成功时 `content` 可为空。错误不得包含堆栈、密钥、连接串或未脱敏工具结果。终态 output 只写一次，重复完成不能覆盖第一次持久结果。

`timed_out` 只属于父 ExecutionWait 的结果状态，不写入仍可能运行的 child Run output，也不伪造 child 终态。父 tool result 会把 wait 的 timed_out 映射成同一版本的结构化错误。

target Agent 的定义 ID、版本和摘要保存在 child Invocation；具体 Agent 选择仍写入 child Run 的 `agent_config`。委派输入不复制 target instructions、工具 Schema 或凭据，避免把可解析的定义快照误当授权。

## 5. 父 checkpoint 与多工具批次

RunState checkpoint 增加版本化 `pending_tool_batch`：

```json
{
  "schema_version": 1,
  "turn": 3,
  "assistant_message": {},
  "calls": [
    {
      "id": "call-id",
      "name": "tool-name",
      "args": {},
      "state": "pending | waiting | completed",
      "result": null
    }
  ],
  "cursor": 1,
  "evidence": []
}
```

checkpoint envelope 从 schema 3 升到 schema 4。schema 1–3 继续按现有字段恢复，视为没有 pending tool batch；正代数 A2A resume 只接受 schema 4 且存在同代批次，避免把旧 checkpoint 猜测成可恢复委派。

assistant tool-call 消息在批次中只保存一次。普通工具完成后，其 result 和规范化 evidence 进入批次；遇到 delegation 时，当前调用标为 `waiting`，其余调用保持 `pending`，cursor 指向当前调用。

父 Run 恢复后：

1. 按 `parent_run_id + tool_call_id` 读取唯一 wait。
2. wait 为 `pending` 时再次返回 waiting，不创建第二个 child Run。
3. wait 为 `ready` 时原子消费结果，把原调用改为 completed，并向 history 追加唯一的 tool result。
4. 从 cursor 后继续处理同批剩余调用；再次遇到 delegation 可以生成下一代等待。
5. 批次全部完成后清除 `pending_tool_batch`，记录一次完整 turn evidence，再进入终止判断或下一轮模型调用。

因此 delegation 可以位于一轮多个串行工具调用的任意位置，不要求它是唯一调用。恢复路径不得调用模型来重建该批次。

## 6. 创建、派发与挂起事务

Runner 处理到 `ask_agent_<target>` 时调用单一 `AgentDelegationService.start(...)`：

1. 锁定 parent Run，并校验租户、状态、父 Invocation 和当前 tool call。
2. 从当前 AgentRegistry 验证 target 存在、启用、`as_tool=true`，且正是本轮已暴露的虚拟工具。
3. 以 Invocation 链长度执行 `AGENT_DELEGATION_MAX_DEPTH` 校验；超过上限时返回结构化工具错误，不创建 child。
4. 幂等查询调用点 `agent-tool:<tool_call_id>`；已有 wait 时复用，且 target/question 摘要不一致则 fail closed。
5. 创建 `execution_mode=delegation` 的 child Run，沿用父 Session、user、application 与 workspace 身份，但不创建 Message。
6. 创建 child Invocation，继承根、应用、环境和 task revision，记录 target 定义事实及调用点。
7. 创建 run→run ExecutionWait（deadline 为当前时间加 `AGENT_DELEGATION_TIMEOUT_SECONDS`）和 child generation-0 outbox。
8. 保存包含完整工具批次的父 checkpoint。
9. parent `dispatch_generation += 1`，状态改为 `waiting_children`，wait 绑定该正代数。
10. 提交后 Runner 返回 `RunOutcome.WAITING`；Worker 原子完成父当前队列项并释放执行锁。

child 的首次 outbox 只能在事务提交后被 relay 看到。不存在“child 已执行但父尚未持久等待”的可见窗口。

## 7. child Runner 模式

Runner 根据 `execution_mode` 分流：

- interactive：保持现有 Session history、summary、memory 和最终 Message 语义。
- delegation：history 只由 target Agent system instructions 与 `input_payload.question` 组成；不加载主 Session 消息、summary 或 MemoryService 结果。

delegation 仍通过正常 ToolRegistry、PolicyService、审批、沙箱、模型路由和租户配额执行 target Agent 的显式工具集合。它不继承调用方临时内存对象或父 UsageMeter；child usage 独立记在 child Run，后续根预算切片再按 Invocation 树聚合。

delegation 循环的上限读取受服务端写入的 `input_payload.max_turns=8`，保持现有 `_run_sub_agent` 默认语义；模型生成的 tool args 不能覆盖该值。interactive Run 继续使用 `settings.MAX_AGENT_TURNS`。

delegation 的完成路径使用 `_finish_delegation`：设置 output、终态、usage 和事件，不写 Message、不调用 session summary/candidate capture。失败和取消路径也先持久化结构化 output，再结算 wait。

child 允许继续执行 `ask_agent_*`，形成多级 A2A 树；不禁止 Agent 名称重复，但以最大 Invocation 深度阻止无限递归。每次调用都创建新的 Run，因此等待图不会通过复用祖先 execution ID 形成闭环。

## 8. 结果结算与父恢复

child 进入 completed/failed/cancelled 时，在同一数据库事务中：

1. 写入不可改写的 `output_payload` 和 child 终态。
2. 把所有仍 pending 的 run→run wait 结算为 ready。
3. 如果 parent 正处于精确的 `waiting_children + resume_generation`，创建该代数的 parent resume outbox。

child 非成功不会自动把父 Run 标为 failed。它被转换为原 `ask_agent_*` 的结构化工具结果，父 Agent 可以解释、重试其他方法或结束任务；只有父自身被取消或恢复契约损坏才直接终止父 Run。

父 Worker 处理正代数恢复时必须同时满足：

```text
resume=true
manual_resume=false
dispatch_generation > 0
parent.status == waiting_children
message generation == parent.dispatch_generation
checkpoint 中存在同代 pending batch
```

满足后先转换为 queued/running，再消费 wait。旧代数、终态父 Run、缺失 checkpoint 或伪造 manual flag 返回 `stale` 并确认消息，不执行模型或工具。

## 9. generation 0 与现有暂停恢复

Runner 接收 `resume`、`manual_resume` 和 `dispatch_generation`：

- 首次运行：`resume=false, generation=0, status=queued`。
- 显式暂停恢复：`resume=true, manual_resume=true, generation=0, status=queued`。
- A2A 系统恢复：`resume=true, manual_resume=false, generation>0, status=waiting_children` 且代数精确匹配。

其他组合均为 stale。现有暂停恢复入口必须显式写 `manual_resume=true`，不能继续只依赖 `resume=true`。Worker 把两个字段和代数同时传给 Runner。

RunQueue 对 `manual_resume` 的校验从 workflow-only 扩展为 `kind in {run, workflow}`，但仍严格要求 `resume=true` 且 generation 0。Run 的暂停恢复服务必须从 tenant-scoped Run→Session 解析 workspace，并携带 Run.application_id；缺失 Session/workspace 时拒绝恢复，不能用空字符串降级。

Runner 返回 WAITING 时保留 RunState，不写 `finished_at`；释放本次沙箱和 Worker 锁，usage 只做阶段性 flush。只有终态才清除 checkpoint 并写 finished_at。

## 10. outbox、workspace 与 Redis 丢投恢复

`ExecutionDispatchOutboxService.enqueue_run` 对 initial/resume 代数、Run/Invocation 绑定和状态执行与 workflow 同级别的 fail-closed 校验。

relay 领取 Run intent 时通过 tenant-scoped Run→Session 查询解析 workspace_id，并把它放入内存 claim 后再提交领取事务。Session 缺失、跨租户或 workspace 为空时不向 Redis 投递；按受控诊断进入重试，达到上限后 dead。无需为 outbox 再复制 workspace 字段。

scheduler 的丢投补偿扩展到 Run：

- generation 0 仅在 Run 为 queued 时可补投。
- 正代数仅在 Run 为 waiting_children 且代数精确匹配时可补投。
- terminal、paused、awaiting_approval、旧代数和已被新代数取代的 intent 不重放。

Redis marker、PEL 回收和原子 ACK/XDEL/marker 删除继续复用现有 generation-aware RunQueue。

现有 `recover_unqueued_runs` 不能抢先直投 outbox-backed child Run。扫描器必须先排除已有 ExecutionDispatchOutbox 的 Run；对没有 outbox 的历史/root queued Run，按 tenant-scoped Run→Session 解析 workspace 和 application 后执行兼容补投。缺失身份事实时记录安全诊断并跳过，不能以空 workspace 投递。

## 11. 取消、超时与恢复扫描

`cancel_run` 对 waiting parent 不能只写 Redis key。取消服务需要锁定 parent Run：

- parent 为 waiting_children 时转为 cancelled，活动 wait 转为 cancelled；提交后向直接 child Run 写取消信号。
- child 可能已经终态或在取消信号到达前完成；迟到结果不能把 cancelled wait 改回 ready，也不能恢复父 Run。
- queued/running/awaiting_approval/paused 的既有取消语义保持兼容。

wait 超时转为 ready(`result_status=timed_out`)，向 parent 交付结构化超时工具结果，并对 child 发出尽力取消信号；不能在没有 child 终态事实时把 child Run 状态伪装为 cancelled。

ExecutionWaitRecovery 扩展为同时扫描 workflow→workflow 和 run→run，但每类通过独立、可测的 handler 处理。Run 路径覆盖：终态 child 漏结算、ready wait 漏 resume intent、父在创建事务提交后崩溃、超时和 Redis 丢投。锁序固定为 parent Run 后 ExecutionWait ID，避免多个 scanner 互锁。

## 12. 事件与可观测性

父 Run 保留兼容事件 `agent.tool.start/end`，并增加结构化事件：

```text
agent.delegation.created
agent.delegation.waiting
agent.delegation.resumed
agent.delegation.result
```

事件只保存 child run/invocation/wait ID、target 引用、状态、代数和安全摘要，不复制委派正文、凭据或完整 child 输出。child Run 继续产生自己的 run/model/tool/approval 事件，通过 Invocation 根关联。

本切片不新增前端页面。后续执行拓扑使用 Invocation + Run + Wait 构建，不从事件文本猜父子关系。

## 13. 并发与故障语义

- 重复处理同一 `tool_call_id` 复用同一 wait/child；参数或 target 不一致时 fail closed。
- child 完成、父恢复 intent 创建、scheduler 补偿可以重复发生，但 wait 结果和 outbox 唯一键保证只接受第一次有效事实。
- 父提交前崩溃时 child/outbox/wait 均不存在；父按原 checkpoint 重试模型，这与当前模型调用崩溃语义一致。
- 父创建事务提交后崩溃时 child 和等待事实完整，scheduler/worker 可恢复，不重新调用模型。
- parent resume 消息锁竞争时留在 PEL，依靠 stale claim 重试；不能 ACK 唯一合法恢复消息。
- 不承诺工具 handler exactly-once。批次 checkpoint 防止 A2A 恢复重复委派，但普通工具在“副作用完成、结果尚未 checkpoint”窗口内仍需要工具自身幂等键；完整 effect exactly-once 不属于本切片。

## 14. 安全与授权

- child、parent、Invocation、wait、Session 和 target Agent 必须属于同一 tenant。
- 所有可进入 A2A 的 root Run 必须有根 Invocation。HTTP `/v1/messages` 与 WebSocket `message.create` 共用一个 root Run 创建服务，原子写入 Run、根 Invocation 和用户 Message；修复 WebSocket 当前绕过 Invocation 的路径。历史无 Invocation Run 在尝试 delegation 时 fail closed，不临时伪造根谱系。
- target 必须是本轮 AgentRegistry 暴露的 `as_tool` Agent；不能仅凭构造工具名调用隐藏或禁用 Agent。
- child 重新解析当前 Policy、ToolRegistry、Binding 和密钥，不从父 checkpoint 复制权限对象或凭据。
- 授权在 child 真正执行时已撤销则按当前策略失败关闭；Invocation 保存的定义事实不赋予历史授权。
- 问题和输出只存在于受租户隔离的 payload/wait；事件和错误诊断只保存安全摘要。

## 15. 非目标

- 不把 handoff 改成 child Run。
- 不实现 Workflow→Agent、Agent→Workflow、动态 AgentInstance、Room 或群消息。
- 不实现根预算预留/结算、跨 Agent/Workflow 的完整取消树或等待环查询 API。
- 不发布稳定公共 Callable 输出 Schema；本次 payload 是 A2A 内部版本化契约。
- 不修改 Commerce 代码，不增加前端虚拟数据，不声明生产上线。

## 16. 验收

1. `ask_agent_*` 产生独立 child Run、child Invocation、run→run wait 和 generation-0 outbox；`transfer_to_*` 仍只在父 Run 内 handoff。
2. child 等待期间父 Worker 释放；child 只看到结构化问题，不读取主会话历史，也不写用户可见 Message、会话摘要或记忆候选。
3. delegation 位于普通工具前、中、后时，恢复均不重新调用模型、不重复 child、不跳过或重排剩余调用。
4. child 成功、失败、取消、超时都回填原 tool_call；非成功由父 Agent 作为工具结果处理。
5. child 先完成、父先等待、父/子重启、重复完成、漏结算、漏派发、Redis marker 丢失和旧代数消息均可恢复或安全判 stale。
6. generation-0 首次运行、显式暂停恢复和正代数 A2A 恢复互不越权。
7. waiting parent 取消后 child 迟到结果不能复活父 Run；超时不伪造 child cancelled 状态。
8. target 禁用、跨租户、隐藏 Agent、调用点参数漂移、缺失 Session/workspace 和超过最大深度全部 fail closed。
9. HTTP 与 WebSocket 创建的 root Run 均有根 Invocation；历史无 Invocation Run 不能通过 delegation 旁路谱系校验。
10. 0213→0214→0213 在 SQLite 和隔离 PostgreSQL 中验证列、约束、`runstatus` enum、ownership marker 与无等待态降级；有 waiting_children 行时降级拒绝。
11. 既有 interactive Runner、approval、pause/resume、handoff、W2W 和 Agent→Workflow 回归保持通过。

## 17. 实施落点

实施文件范围：

- `thor/domain/models.py`：Run 字段与状态。
- `thor/alembic/versions/20260922_0214_*`：迁移和 enum 回退。
- `thor/execution/runner.py`：delegation 模式、批次断点和恢复栅栏。
- `thor/execution/run_creation.py`：HTTP/WebSocket 共用的 root Run + Invocation + Message 创建事务。
- `thor/execution/delegation.py`：AgentDelegationService 的 child Run/wait/outbox/checkpoint 原子事务与幂等校验。
- `thor/execution/invocations.py`：复用并强化 child 调用校验，不改变状态权威。
- `thor/execution/waits.py`：run→run 创建、结算、消费和恢复。
- `thor/execution/dispatch_outbox.py`：Run producer、workspace 解析与丢投补偿。
- `thor/execution/worker.py`、`thor/scheduling/queue.py`：Runner 代数/manual flag 透传和通用 relay。
- `thor/scheduling/scheduler.py`：暂停恢复身份补全及 legacy queued-run 与 outbox-backed Run 分流。
- `thor/runtime/state.py`：版本化 pending tool batch。
- `thor/api/routes_run.py`：等待态取消与显式暂停恢复接线。
- `thor/platform/api/routes_ws.py`：改用共享 root Run 创建服务，消除无 Invocation 旁路。
- `thor_platform/config.py`：委派最大深度和默认超时配置及校验。
- `backend/tests/`：迁移、事务、Runner、队列、恢复、取消和兼容回归。

实施必须以红测开始，并在代码改动同批同步根 `README.md`、`thor/README.md` 和本组状态文档。
