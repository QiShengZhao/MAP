# M2 Workflow→Workflow 持久等待设计

**状态：** 已批准总纲下的实现级设计  
**范围：** 只收口 Workflow→Workflow 的等待、结果、唤醒与恢复；不在本切片实现 A2A、W2A、A2W、根预算或跨类型取消。

## 1. 问题

当前同步子流程节点创建独立 WorkflowRun 后，每两秒轮询一次子状态。父流程在整个等待期间占用 Worker 槽位；进程重启会丢失内存中的等待位置；父流程再次执行还可能重复创建子流程。已有 0212 outbox 只保证新 WorkflowRun 的首次派发意图可恢复，不能表示父子等待或多次恢复派发。

## 2. 决策

保留 WorkflowRun 和 WorkflowNodeRun 为执行状态权威，新增 PLATFORM-owned `ExecutionWait` 作为父子等待及结果交付事实，不新建另一套 Run 状态机。

- 子 WorkflowRun、子 Invocation、首次派发 intent 与 wait 在同一子事务创建。
- 父节点未获得结果时保存为 `waiting`，父 WorkflowRun 保存为 `waiting_children`，引擎返回正常 `waiting` 结果并释放 Worker。
- 子流程终态在同一事务把结构化结果写入 wait；只有父流程已经持久化为等待态时才创建恢复派发 intent。
- 子先完成时 wait 可先进入 `ready`；父流程随后登记等待时根据数据库事实补建恢复 intent，不依赖事件先后顺序。
- 父流程恢复时按原 `run_id + node_id` 找回 wait。`ready` 结果只消费一次；`pending` 不创建第二个子流程，而是再次挂起。
- scheduler 扫描终态子流程、到期 wait 以及漏建的恢复 intent，补偿进程崩溃或事件遗漏。

## 3. 恢复代数

`WorkflowRun.dispatch_generation` 表示当前可接受的派发代数，首次运行固定为 0。每次从 running 进入 `waiting_children` 时加一，并把同批未消费 wait 绑定到该代数。

`ExecutionDispatchOutbox` 增加 `dispatch_generation`，唯一键改为：

```text
(tenant_id, execution_kind, execution_id, dispatch_generation)
```

Redis marker 同样包含代数。Worker 把队列携带的代数传入引擎，并在 handled outcome 后以原子完成协议 ACK、删除对应流记录和 marker。旧代数恢复消息返回 `stale` 并被确认，不能覆盖新状态；若 Redis 的流记录与 marker 整体丢失，scheduler 只会从仍精确等待该代数的数据库 outbox 事实补投。

## 4. ExecutionWait 最小契约

```text
id / tenant_id / invocation_id
parent_execution_kind / parent_execution_id / parent_node_id
child_execution_kind / child_execution_id
status: pending | ready | consumed | cancelled
resume_generation
deadline_at
result_status / result / error
settled_at / consumed_at / created_at / updated_at
```

唯一性分别约束子 Invocation 和父 Workflow 节点实例，防止同一逻辑调用创建多个等待记录。结果只包含子流程公开兼容输出的现状聚合；公共输出 Schema 将在后续 M2 切片补齐，不能把本次聚合宣称为稳定跨版本 API。

## 5. 状态流

```text
parent running
  -> child + invocation + wait(pending) + dispatch(0)
  -> parent node waiting + parent waiting_children + generation N
  -> child terminal -> wait ready + parent dispatch(N)
  -> parent resume(N) -> wait consumed -> node completed/failed
```

超时由恢复扫描把 `pending` 变为 `ready(result_status=timed_out)` 并唤醒父流程。超时不修改子 WorkflowRun，也不伪装成子流程已取消。

## 6. 并发与故障语义

- 不承诺分布式 exactly-once；数据库唯一键、稳定 Invocation 和代数 marker 提供至少一次派发下的幂等恢复。
- 多个并行等待节点可以共享一次父恢复代数。任一结果到达即可唤醒父流程；仍未就绪的节点保持原 wait，并在下一次挂起时绑定新代数。
- 子完成与父挂起并发时，无论谁先提交，后提交方都检查对方的持久事实并补建 intent。
- 重复子完成只读取已有 `ready/consumed` wait，不改写结果、不增加恢复代数。
- `wait=false` 子流程继续使用现有异步触发语义，不创建 ExecutionWait。

## 7. 非目标

- 不把现有 approval 轮询一并改造。
- 不实现根预算预留/结算、跨层取消传播或等待环检测。
- 不实现 Agent 调用方向或前端拓扑。
- 不修改 Commerce 代码。

## 8. 验收

1. 父流程等待时 Worker 正常确认当前队列项并释放槽位。
2. 子先完成、父先等待、重复完成、漏派发和重启扫描都只恢复同一父节点，不创建第二个子流程。
3. 旧恢复代数不能执行或删除新代数 marker。
4. 子成功结果回填原节点；子失败/取消/超时通过原节点失败路径传播。
5. 0212→0213 和 0213→0212 的对象所有权、列、约束与索引有独立迁移测试。
