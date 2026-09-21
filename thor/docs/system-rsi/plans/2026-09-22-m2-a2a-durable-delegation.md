# M2 Agent→Agent Durable Delegation Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task.

**Goal:** 将 `ask_agent_*` 从父 Runner 内的临时子循环升级为独立、持久、可恢复的 child Run，同时保持 `transfer_to_*` 为同一 Run 内 handoff。

**Architecture:** Run 继续作为 Agent 执行状态权威；ExecutionInvocation 保存不可变调用身份和谱系；ExecutionWait 保存父子等待与结果交付；ExecutionDispatchOutbox 保存数据库到 Redis 的派发意图。父 Run 在一个事务内创建 child Run、child Invocation、wait、generation-0 outbox、schema-4 checkpoint，并进入 `waiting_children`；child 终态在一个事务内写结构化输出、结算 wait、创建父恢复 outbox。父恢复只继续原始工具批次，不重新请求模型生成委派决定。

**Tech Stack:** Python 3.11、FastAPI、SQLAlchemy async ORM、Alembic、PostgreSQL、SQLite、Redis Streams、pytest、React/TypeScript 前端保持不变。

**Approved design:** [2026-09-22-m2-a2a-durable-delegation-design.md](./2026-09-22-m2-a2a-durable-delegation-design.md)

## Implementation rules

- 严格使用测试驱动：每个行为先写失败测试，确认失败原因，再写最小实现，再跑聚焦回归。
- 每个任务的代码、测试、配置、迁移变更必须在同一提交更新仓库根 `README.md`；同时更新 `thor/README.md` 的 Thor 能力状态。
- 不把待实现能力写成已部署或已生产验证；文档必须区分“已实现”“已测试”“尚未部署”。
- 不修改 Commerce、`MAPstore/` 或 `MAPstore/webfront/`。
- 不实现 W2A、A2W、动态群聊、根预算、经历记忆、前端新页面或公开 callable schema。
- 不承诺 handler exactly-once；只保证数据库事实幂等和 at-least-once 投递安全。
- 每个提交前执行对应聚焦测试和 `git diff --check`，并确认暂存区同时包含 `README.md`。

## File map

### New files

- `thor/alembic/versions/20260922_0214_agent_delegation_runtime.py`：Run 字段、状态枚举和约束迁移。
- `thor/execution/run_creation.py`：HTTP 与 WebSocket 共用的根 Run、Invocation、Message 原子创建服务。
- `thor/execution/delegation.py`：A2A 启动、child 终态结算、父恢复和超时映射服务。
- `backend/tests/test_agent_delegation_migration_0214.py`：SQLite/PostgreSQL 迁移契约。
- `backend/tests/test_agent_delegation_service.py`：委派事务、授权、幂等、深度和结算测试。
- `backend/tests/test_agent_delegation_runner.py`：delegation child 与父工具批次恢复测试。
- `backend/tests/test_agent_delegation_e2e.py`：完整 A2A 生命周期、重复投递、取消和超时测试。
- `backend/tests/test_run_creation.py`：HTTP/WebSocket 根执行一致性测试。
- `backend/tests/test_run_quota.py`：等待父 Run 的活动配额测试。

### Existing files to modify

- `thor/domain/models.py`
- `thor/domain/execution_wait_models.py`
- `thor_platform/config.py`
- `thor/runtime/state.py`
- `thor/runtime/agents.py`
- `thor/execution/runner.py`
- `thor/execution/invocations.py`
- `thor/execution/dispatch_outbox.py`
- `thor/execution/waits.py`
- `thor/execution/worker.py`
- `thor/execution/run_statemachine.py`
- `thor/scheduling/queue.py`
- `thor/scheduling/scheduler.py`
- `thor/api/routes_run.py`
- `thor/platform/api/routes_ws.py`
- `thor/platform/api/routes_risk.py`
- `thor/scripts/t17_migration_release_gate.py`
- `backend/tests/test_alembic_revision_scan.py`
- `backend/tests/test_execution_dispatch_outbox.py`
- `backend/tests/test_execution_waits.py`
- `backend/tests/test_queue_reliability.py`
- `backend/tests/test_runner_invocation_identity.py`
- `backend/tests/test_runner_tool_cache.py`
- `backend/tests/test_pause_resume_e2e.py`
- `backend/tests/test_runner_memory.py`
- `backend/tests/test_runner_signal_events.py`
- `backend/tests/test_runner_session_discipline.py`
- `backend/tests/test_runner_evidence.py`
- `backend/tests/test_runner_loop_engine.py`
- `backend/tests/test_runner_paradigm.py`
- `backend/tests/test_runner_reliability.py`
- `backend/tests/test_statemachine.py`
- `README.md`
- `thor/README.md`

## Approved-spec coverage

| Design section | Implementation tasks |
|---|---|
| 1–2. Problem and invariants | Tasks 2, 6, 7, 8, 9 |
| 3. Migration and Run model | Task 1 |
| 4. Input/output payloads | Tasks 6, 7, 10 |
| 5. Parent checkpoint and tool batch | Tasks 2, 8 |
| 6. Atomic creation, dispatch and suspension | Tasks 4, 5, 6, 8 |
| 7. Delegation child Runner | Task 7 |
| 8. Settlement and parent resume | Tasks 5, 7, 8, 9 |
| 9. Generation-0 compatibility | Tasks 8, 9 |
| 10. Outbox, workspace and Redis recovery | Tasks 4, 9, 10 |
| 11. Cancellation, timeout and recovery scan | Task 10 |
| 12. Events and observability | Tasks 7, 8, 11 |
| 13. Concurrency and failure semantics | Tasks 5, 6, 8, 9, 10, 11 |
| 14. Security and authorization | Tasks 3, 6, 7, 10 |
| 15. Non-goals | Implementation rules and Tasks 8, 11, 12 |
| 16. Acceptance criteria | Tasks 1–11, consolidated in Task 11 |
| 17. Implementation locations | File map and Tasks 1–12 |

## Fixed contracts

### Run and status

```python
class RunStatus(str, Enum):
    queued = "queued"
    running = "running"
    awaiting_approval = "awaiting_approval"
    paused = "paused"
    waiting_children = "waiting_children"
    completed = "completed"
    failed = "failed"
    cancelled = "cancelled"

class RunExecutionMode(str, Enum):
    interactive = "interactive"
    delegation = "delegation"
```

Run 新增 `dispatch_generation: int = 0`、`execution_mode`、非空 JSON `input_payload` 与 `output_payload`。`waiting_children` 计入活动配额。

配置固定为 `AGENT_DELEGATION_MAX_DEPTH: int = 8` 与 `AGENT_DELEGATION_TIMEOUT_SECONDS: int = 900`，两者只接受正整数。

### Delegation payloads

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

```json
{
  "schema_version": 1,
  "status": "completed",
  "content": "child result text",
  "error": {}
}
```

`status` 只允许 `completed | failed | cancelled`。失败的 `error` 固定为 `{"code": "stable_machine_code", "message": "sanitized diagnostic"}`；成功时为空对象。错误不得写堆栈、密钥、模型原始凭据或内部连接信息。`timed_out` 只属于 wait；父工具结果把超时映射为 schema-1 结构化错误，不伪造 child 终态。

### Checkpoint schema 4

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
  "cursor": 0,
  "evidence": []
}
```

以上对象存入 schema-4 checkpoint envelope 的 `pending_tool_batch`。`calls` 保存原始顺序和完整 tool call；`cursor` 指向当前未完成调用；结果必须保留原始 `tool_call_id`。恢复不得重新请求模型，也不得重新执行 `cursor` 之前的调用。

### Dispatch truth table

| Message kind | `resume` | `manual_resume` | generation | Stored status | Accept |
|---|---:|---:|---:|---|---|
| Initial Run | false | false | 0 | queued | yes |
| Explicit manual resume | true | true | 0 | queued | yes |
| System A2A resume | true | false | positive exact value | waiting_children | yes, schema-4 batch required |
| Any other combination | any | any | any | any | stale |

## Task 1: Add the 0214 Run schema and state contract

**Files:**

- Create: `thor/alembic/versions/20260922_0214_agent_delegation_runtime.py`
- Create: `backend/tests/test_agent_delegation_migration_0214.py`
- Create: `backend/tests/test_run_quota.py`
- Modify: `thor/domain/models.py`
- Modify: `thor/execution/run_statemachine.py`
- Modify: `thor_platform/config.py`
- Modify: `thor/api/routes_run.py`
- Modify: `thor/scripts/t17_migration_release_gate.py`
- Modify: `backend/tests/test_alembic_revision_scan.py`
- Modify: `backend/tests/test_config.py`
- Modify: `backend/tests/test_statemachine.py`
- Modify: `README.md`
- Modify: `thor/README.md`

### Step 1: Write failing model, config and transition tests

- [ ] In `backend/tests/test_agent_delegation_migration_0214.py`, assert the ORM exposes all four Run fields with non-null/default contracts and both enums.
- [ ] In `backend/tests/test_statemachine.py`, add transitions for `running -> waiting_children` and `waiting_children -> queued | cancelled | failed`; assert unrelated transitions remain rejected.
- [ ] Add config tests proving defaults are depth `8` and timeout `900`, and zero, negative, non-integer values fail settings construction.
- [ ] In `backend/tests/test_run_quota.py`, prove both risk throttling and policy concurrency count `waiting_children` as active.

Run:

```bash
/Users/feifei/MAP/.venv-test/bin/python -m pytest \
  backend/tests/test_agent_delegation_migration_0214.py \
  backend/tests/test_alembic_revision_scan.py \
  backend/tests/test_config.py \
  backend/tests/test_statemachine.py \
  backend/tests/test_run_quota.py -q
```

Expected: FAIL because revision 0214, the fields, enums and transitions do not exist.

### Step 2: Implement the ORM, settings and state machine

- [ ] Add `WAITING_CHILDREN` and `RunExecutionMode` to `thor/domain/models.py`.
- [ ] Add the four Run columns with Python and server defaults matching the approved contract.
- [ ] Add both positive-integer settings to `thor_platform/config.py` with dedicated Pydantic field validation.
- [ ] Extend `ALLOWED_TRANSITIONS` in `thor/execution/run_statemachine.py` only with the approved edges.
- [ ] Include `waiting_children` in every active Run quota query without changing terminal-state semantics.

### Step 3: Implement migration 0214 fail closed

- [ ] Set `revision = "0214"` and `down_revision = "0213"`.
- [ ] Add columns, defaults, non-null constraints and an `execution_mode` check/enum contract for SQLite and PostgreSQL.
- [ ] On PostgreSQL, explicitly add `waiting_children` to `runstatus` before any row can use it.
- [ ] Use ownership markers before reusing named checks, enums or helper objects.
- [ ] On downgrade, reject while any row has `status = 'waiting_children'`; otherwise rebuild the old enum, cast the column, drop the expanded enum and rename the replacement.
- [ ] Remove only objects owned by 0214.

### Step 4: Extend migration release gates

- [ ] Update expected head and chain from 0213 to 0214 in `thor/scripts/t17_migration_release_gate.py`.
- [ ] Add SQLite upgrade/downgrade checks for type, default, non-null and execution-mode constraints.
- [ ] Add PostgreSQL enum upgrade and fail-closed downgrade checks.
- [ ] Update the dynamic fake graph from head 0213/parent 0212/count 203 to head 0214/parent 0213/count 204; this fixture count is synthetic and must not be confused with the real 206-file scan.

Run:

```bash
python3 thor/scripts/check_alembic_revisions.py
/Users/feifei/MAP/.venv-test/bin/python -m pytest \
  backend/tests/test_agent_delegation_migration_0214.py \
  backend/tests/test_alembic_revision_scan.py \
  backend/tests/test_config.py \
  backend/tests/test_statemachine.py \
  backend/tests/test_run_quota.py -q
```

Expected: PASS and the revision scanner reports one head at 0214 with 206 migrations.

### Step 5: Document and commit

- [ ] Update both READMEs with the new schema/state as implemented but not deployed.
- [ ] Confirm `git diff --check` passes and staged code is accompanied by staged `README.md`.

```bash
git add README.md thor/README.md thor/domain/models.py thor/execution/run_statemachine.py \
  thor_platform/config.py thor/api/routes_run.py \
  thor/alembic/versions/20260922_0214_agent_delegation_runtime.py thor/scripts/t17_migration_release_gate.py \
  backend/tests/test_agent_delegation_migration_0214.py backend/tests/test_alembic_revision_scan.py \
  backend/tests/test_config.py backend/tests/test_statemachine.py backend/tests/test_run_quota.py
git commit -m "feat(thor): add durable agent delegation schema"
```

## Task 2: Upgrade checkpoints to schema 4 with an exact pending tool batch

**Files:**

- Modify: `thor/runtime/state.py`
- Modify: `thor/execution/runner.py`
- Modify: `backend/tests/test_runner_tool_cache.py`
- Modify: `backend/tests/test_pause_resume_e2e.py`
- Modify: `README.md`
- Modify: `thor/README.md`

### Step 1: Write failing serialization and compatibility tests

- [ ] Assert a schema-4 checkpoint round-trips a schema-1 batch containing `turn`, `assistant_message`, ordered full `calls`, per-call `state/result`, `cursor` and normalized `evidence` without changing tool IDs.
- [ ] Assert schema-3 checkpoints still restore with no pending batch.
- [ ] Assert malformed cursor bounds, invalid call states, duplicate call IDs and results not belonging to a call fail closed.
- [ ] Assert the state service does not discard `pending_tool_batch` when rebuilding its envelope.

Run:

```bash
/Users/feifei/MAP/.venv-test/bin/python -m pytest \
  backend/tests/test_runner_tool_cache.py \
  backend/tests/test_pause_resume_e2e.py -q
```

Expected: FAIL because checkpoint schema is 3 and the state envelope has no batch field.

### Step 2: Implement a typed schema-4 batch

- [ ] Set `CHECKPOINT_SCHEMA_VERSION = 4`.
- [ ] Add a single normalization/validation function used by both save and restore paths.
- [ ] Preserve schema-3 compatibility while always writing schema 4 for new checkpoints.
- [ ] Make `StateService.checkpoint` accept and persist the normalized schema-1 batch rather than copying arbitrary unvalidated JSON.
- [ ] Keep `pending_tool_call` backward compatibility only for existing schema-3 approval checkpoints; do not use it for A2A.

### Step 3: Expose Runner batch save/restore primitives

- [ ] Restore the pending batch into explicit Runner fields.
- [ ] Add one helper that checkpoints the full batch after each completed tool and immediately before entering `waiting_children`.
- [ ] Ensure the helper advances `cursor` only after the corresponding result and evidence are durable in checkpoint data.
- [ ] Do not yet alter `ask_agent_*`; Task 8 connects the batch to delegation.

Run the tests from Step 1. Expected: PASS.

### Step 4: Document and commit

```bash
git add README.md thor/README.md thor/runtime/state.py thor/execution/runner.py \
  backend/tests/test_runner_tool_cache.py backend/tests/test_pause_resume_e2e.py
git commit -m "feat(thor): persist pending agent tool batches"
```

## Task 3: Unify HTTP and WebSocket root Run creation

**Files:**

- Create: `thor/execution/run_creation.py`
- Create: `backend/tests/test_run_creation.py`
- Modify: `thor/api/routes_run.py`
- Modify: `thor/platform/api/routes_ws.py`
- Modify: `README.md`
- Modify: `thor/README.md`

### Step 1: Write failing shared-creation tests

- [ ] Test one service call creates a root Run, root Invocation and input Message in one transaction.
- [ ] Assert `Message.run_id`, `Run.application_id`, workspace identity, tenant identity, user identity and invocation facts are all consistent.
- [ ] Force Invocation insertion failure and assert Run and Message are both rolled back.
- [ ] Exercise the extracted WebSocket `message.create` command handler directly and assert it delegates to the shared service.
- [ ] Keep a route-level HTTP regression proving `/v1/messages` delegates to the same service.

Run:

```bash
/Users/feifei/MAP/.venv-test/bin/python -m pytest backend/tests/test_run_creation.py -q
```

Expected: FAIL because WebSocket creation omits Invocation and the two ingress paths are separate.

### Step 2: Implement the shared transaction service

- [ ] Move `_agent_invocation_facts` and root creation orchestration into `thor/execution/run_creation.py`.
- [ ] Accept explicit tenant, user, application, workspace, session, agent and input text; do not infer an empty workspace.
- [ ] Create Run with `execution_mode=interactive`, root Invocation and input Message before a single commit.
- [ ] Return immutable IDs/facts needed by ingress handlers; queue only after commit.
- [ ] Keep HTTP response shape and WebSocket frame shape backward compatible.

### Step 3: Rewire both ingress paths

- [ ] Replace duplicate HTTP transaction logic with the service.
- [ ] Extract the WebSocket `message.create` body into an async command function that is testable without cross-event-loop `TestClient` behavior.
- [ ] Resolve application and workspace before calling the service; reject missing or cross-tenant facts.
- [ ] Queue the returned Run with exact workspace and application identity.

Run:

```bash
/Users/feifei/MAP/.venv-test/bin/python -m pytest \
  backend/tests/test_run_creation.py \
  backend/tests/test_runner_invocation_identity.py -q
```

Expected: PASS.

### Step 4: Document and commit

```bash
git add README.md thor/README.md thor/execution/run_creation.py thor/api/routes_run.py \
  thor/platform/api/routes_ws.py backend/tests/test_run_creation.py
git commit -m "refactor(thor): unify root agent run creation"
```

## Task 4: Extend the dispatch outbox to Run producers and recovery

**Files:**

- Modify: `thor/execution/dispatch_outbox.py`
- Modify: `thor/execution/worker.py`
- Modify: `thor/scheduling/scheduler.py`
- Modify: `backend/tests/test_execution_dispatch_outbox.py`
- Modify: `backend/tests/test_queue_reliability.py`
- Modify: `README.md`
- Modify: `thor/README.md`

### Step 1: Write failing Run outbox tests

- [ ] Test `enqueue_run` writes `execution_kind=run`, `execution_id`, application, workspace, resume flags and generation.
- [ ] Test relay resolves workspace through tenant-scoped `Run -> Session` and never emits an empty workspace for a valid Run.
- [ ] Test duplicate relay claims are harmless and the Redis marker includes kind, ID, generation and resume mode.
- [ ] Test Run lost-delivery rearm returns stale `sent` rows to retry without creating a second intent.
- [ ] Test Run producer rejects a Run whose tenant or Invocation binding does not match the requested outbox fact.
- [ ] Test `recover_unqueued_runs` does not directly enqueue a Run already backed by a live outbox row.
- [ ] Test legacy queued Runs without outbox are repaired with exact workspace/application identity.

Run:

```bash
/Users/feifei/MAP/.venv-test/bin/python -m pytest \
  backend/tests/test_execution_dispatch_outbox.py \
  backend/tests/test_queue_reliability.py -q
```

Expected: FAIL because the producer and rearm logic currently cover only WorkflowRun and scheduler repair drops identity.

### Step 2: Implement the Run producer and relay facts

- [ ] Add a Run-specific producer that writes the outbox in the caller’s existing database transaction.
- [ ] Require tenant, application, workspace, generation, `resume` and `manual_resume`; validate combinations against the fixed truth table.
- [ ] In relay claim processing, tenant-scope the Run and Session joins and pass resolved workspace/application to the queue.
- [ ] Use the existing lease, backoff, dead-letter and idempotent marker mechanisms; do not add another relay.

### Step 3: Add Run rearm and scheduler repair

- [ ] Generalize lost-delivery rearm to both execution kinds while preserving kind-specific state checks.
- [ ] Make `recover_unqueued_runs` exclude Run rows with active pending/sending/sent outbox intent.
- [ ] For legacy repair only, resolve tenant-scoped Session workspace and Run application before enqueue.
- [ ] Fail closed on missing or mismatched identity instead of sending empty strings.
- [ ] Do not rearm terminal, paused, awaiting-approval, old-generation or superseded Run intents.

Run the tests from Step 1. Expected: PASS.

### Step 4: Document and commit

```bash
git add README.md thor/README.md thor/execution/dispatch_outbox.py thor/execution/worker.py \
  thor/scheduling/scheduler.py backend/tests/test_execution_dispatch_outbox.py \
  backend/tests/test_queue_reliability.py
git commit -m "feat(thor): dispatch agent runs through the outbox"
```

## Task 5: Add a separate run-to-run wait algebra

**Files:**

- Modify: `thor/execution/waits.py`
- Modify: `thor/domain/execution_wait_models.py`
- Modify: `backend/tests/test_execution_waits.py`
- Modify: `README.md`
- Modify: `thor/README.md`

### Step 1: Write failing A2A wait tests

- [ ] Create a `run -> run` wait with `parent_node_id` equal to the original `tool_call_id` and a deadline from settings.
- [ ] Assert creation rejects cross-tenant, self-child, missing Invocation lineage and a child unrelated to the parent Invocation.
- [ ] Assert result settlement is immutable: the first child terminal output wins and duplicate identical settlement is harmless.
- [ ] Assert conflicting second settlement fails closed.
- [ ] Assert completing, failing or cancelling a child creates exactly one parent-resume outbox at the positive `resume_generation` already bound to the wait.
- [ ] Assert parent status must be `waiting_children` before system resume is produced.
- [ ] Assert timeout stores wait status `timed_out` and a parent tool-result error, without changing child output/status.
- [ ] Preserve every W2W result-shape and generation test unchanged.

Run:

```bash
/Users/feifei/MAP/.venv-test/bin/python -m pytest backend/tests/test_execution_waits.py -q
```

Expected: FAIL because existing wait handlers are WorkflowRun-specific.

### Step 2: Implement explicit A2A handlers

- [ ] Keep W2W functions intact and add separate Run handlers with typed inputs and outputs.
- [ ] Resolve parent and child by tenant and validate Invocation ancestry before insert.
- [ ] Require the wait’s positive `resume_generation` to equal the locked parent Run generation before creating a matching resume outbox.
- [ ] Map child terminal output payload to the wait result without exposing internal error details.
- [ ] Map cancellation, failure and timeout to a structured schema-1 parent tool result.
- [ ] Store timeout only on ExecutionWait; signal child cancellation after the parent transaction but do not manufacture a child terminal state.

### Step 3: Verify both wait algebras

```bash
/Users/feifei/MAP/.venv-test/bin/python -m pytest \
  backend/tests/test_execution_waits.py \
  backend/tests/test_workflow.py \
  backend/tests/test_workflow_agent_node.py -q
```

Expected: PASS for A2A and existing W2W behavior.

### Step 4: Document and commit

```bash
git add README.md thor/README.md thor/execution/waits.py thor/domain/execution_wait_models.py \
  backend/tests/test_execution_waits.py
git commit -m "feat(thor): add durable agent run waits"
```

## Task 6: Create AgentDelegationService and immutable lineage depth

**Files:**

- Create: `thor/execution/delegation.py`
- Create: `backend/tests/test_agent_delegation_service.py`
- Modify: `thor/execution/invocations.py`
- Modify: `thor/runtime/agents.py`
- Modify: `README.md`
- Modify: `thor/README.md`

### Step 1: Write failing authorization and lineage tests

- [ ] Test exact target lookup rejects an unknown agent instead of falling back to the default agent.
- [ ] Test target must be enabled, `as_tool`, and present in the caller’s exposed `agent_tools` set.
- [ ] Test invocation depth walks tenant-scoped parent links, verifies one root, detects cycles and rejects missing parents.
- [ ] Test depth equal to the configured maximum is rejected before creating child facts.
- [ ] Test child Invocation inherits root, tenant, application, environment and task revision from the parent.
- [ ] Test child callsite is exactly `agent-tool:<tool_call_id>`.
- [ ] Test cross-tenant parent/Session/Invocation/target facts and historical Runs without a root Invocation fail closed.

Run:

```bash
/Users/feifei/MAP/.venv-test/bin/python -m pytest \
  backend/tests/test_agent_delegation_service.py \
  backend/tests/test_runner_invocation_identity.py -q
```

Expected: FAIL because exact authorization, lineage depth and AgentDelegationService are absent.

### Step 2: Add a safe exact-agent lookup

- [ ] Add an exact lookup API to `AgentRegistry` that returns no result or raises for a missing key and never invokes default fallback.
- [ ] Leave the existing interactive fallback behavior unchanged for callers that explicitly rely on it.
- [ ] Resolve and freeze target definition ID/version/hash into child Invocation facts.

### Step 3: Add lineage-depth calculation

- [ ] Implement one iterative ancestry function in `thor/execution/invocations.py`.
- [ ] Tenant-scope every parent read, track visited IDs, validate root consistency and cap traversal before unbounded work.
- [ ] Return the number of parent edges so a root has depth zero and the first child has depth one.

### Step 4: Implement the atomic start transaction

- [ ] Add `AgentDelegationService.start` with explicit parent Run ID, caller Invocation ID, caller Agent, target Agent, question, `tool_call_id`, turn, assistant message, ordered calls, cursor, prior results and prior evidence.
- [ ] Lock the parent Run, verify it is running, and verify caller Invocation and tenant/application/workspace identities.
- [ ] Validate exact target authorization and depth before writing any child row.
- [ ] Derive the idempotency callsite `agent-tool:<tool_call_id>` and look up an existing child Invocation under the same parent.
- [ ] On retry, return the existing child/wait only when target and normalized question match; reject drift.
- [ ] Create child Run in `queued/delegation` mode with schema-1 input, the same Session/user/application/workspace identity, and initial `output_payload={}`.
- [ ] Set child `agent_config` to the exact target while keeping instructions, tool schemas, bindings and credentials out of `input_payload`.
- [ ] Create child Invocation, `run -> run` wait, generation-0 outbox and schema-4 parent checkpoint.
- [ ] Increment `parent.dispatch_generation` by one, bind that positive value to the wait, transition the parent to `waiting_children`, and commit every fact together.
- [ ] Return child Run ID, wait ID and dispatch facts only after successful commit.

### Step 5: Prove rollback and idempotency

- [ ] Inject failure at child Run, Invocation, wait, outbox, checkpoint and parent-transition boundaries and assert no partial graph survives.
- [ ] Assert an outbox relay using a separate transaction cannot observe the child intent before the start transaction commits.
- [ ] Retry the identical callsite and assert the same child/wait/outbox facts are returned.
- [ ] Retry with changed target or question and assert fail-closed conflict.

Run:

```bash
/Users/feifei/MAP/.venv-test/bin/python -m pytest backend/tests/test_agent_delegation_service.py -q
```

Expected: PASS.

### Step 6: Document and commit

```bash
git add README.md thor/README.md thor/execution/delegation.py thor/execution/invocations.py \
  thor/runtime/agents.py backend/tests/test_agent_delegation_service.py
git commit -m "feat(thor): create durable agent delegations"
```

## Task 7: Run delegation children without main-session memory side effects

**Files:**

- Create: `backend/tests/test_agent_delegation_runner.py`
- Modify: `thor/execution/runner.py`
- Modify: `backend/tests/test_runner_memory.py`
- Modify: `backend/tests/test_runner_session_discipline.py`
- Modify: `backend/tests/test_runner_signal_events.py`
- Modify: `README.md`
- Modify: `thor/README.md`

### Step 1: Write failing child-mode isolation tests

- [ ] For `execution_mode=delegation`, assert history starts only from structured `input_payload.question` and target system instructions.
- [ ] Assert child execution does not load Session messages, summary or stored memories.
- [ ] Assert child completion writes no visible Message and produces no summary or memory candidate.
- [ ] Assert child has its own UsageMeter and uses normal model, policy, tool, approval, sandbox and quota enforcement.
- [ ] Assert child terminal states write one immutable schema-1 `output_payload` for completed, failed and cancelled outcomes.
- [ ] Assert a repeated finalization cannot rewrite an existing terminal output.
- [ ] Assert compatibility events `agent.tool.start/end` remain, and `agent.delegation.created/waiting/resumed/result` contain only safe IDs, target reference, status, generation and safe summary.
- [ ] Revoke a target policy/tool binding after parent creation and assert the child re-resolves current policy, bindings and secrets and fails closed.

Run:

```bash
/Users/feifei/MAP/.venv-test/bin/python -m pytest \
  backend/tests/test_agent_delegation_runner.py \
  backend/tests/test_runner_memory.py \
  backend/tests/test_runner_session_discipline.py \
  backend/tests/test_runner_signal_events.py -q
```

Expected: FAIL because Runner currently treats every Run as interactive and `_finish` always updates main-session artifacts.

### Step 2: Implement child input and history isolation

- [ ] Branch only at the Runner’s input/history boundary based on `execution_mode`.
- [ ] Validate schema-1 input before model execution and enforce `max_turns=8` from the payload contract.
- [ ] Preserve normal target Agent resolution, policy checks, approval behavior, sandbox lifecycle and tool registry.
- [ ] Construct a fresh UsageMeter for the child invocation.

### Step 3: Implement child finalization and wait settlement

- [ ] Split interactive finalization from delegation finalization.
- [ ] For delegation, atomically lock the child, write output once, settle active waits and create the parent resume outbox.
- [ ] Do not create a visible Message, summary update or memory candidate.
- [ ] If parent wait is already cancelled/timed out or parent is terminal, keep child terminal truth but do not revive the parent.
- [ ] Sanitize errors before persistence and event emission.

### Step 4: Verify isolation and existing interactive behavior

```bash
/Users/feifei/MAP/.venv-test/bin/python -m pytest \
  backend/tests/test_agent_delegation_runner.py \
  backend/tests/test_runner_memory.py \
  backend/tests/test_runner_session_discipline.py \
  backend/tests/test_runner_signal_events.py \
  backend/tests/test_runner_evidence.py -q
```

Expected: PASS.

### Step 5: Document and commit

```bash
git add README.md thor/README.md thor/execution/runner.py \
  backend/tests/test_agent_delegation_runner.py backend/tests/test_runner_memory.py \
  backend/tests/test_runner_session_discipline.py backend/tests/test_runner_signal_events.py
git commit -m "feat(thor): isolate delegated agent execution"
```

## Task 8: Suspend and resume the exact parent tool batch

**Files:**

- Modify: `thor/execution/runner.py`
- Modify: `thor/runtime/state.py`
- Modify: `backend/tests/test_agent_delegation_runner.py`
- Modify: `backend/tests/test_runner_tool_cache.py`
- Modify: `backend/tests/test_runner_loop_engine.py`
- Modify: `README.md`
- Modify: `thor/README.md`

### Step 1: Write failing batch lifecycle tests

- [ ] Build a model response containing an ordinary tool, `ask_agent_target`, and another ordinary tool in one ordered batch.
- [ ] Assert the first tool executes once, delegation persists the full batch, parent enters waiting, and the final tool has not run.
- [ ] Resume with child result and assert the original `tool_call_id` receives exactly one tool result, then the remaining original tool runs once.
- [ ] Resume while the wait is still pending and assert the parent remains waiting without creating another child or advancing the cursor.
- [ ] Assert resume performs no model request until the saved batch is complete.
- [ ] Crash after each cursor position and assert completed tools are never repeated.
- [ ] Assert `transfer_to_*` remains an in-Run handoff and creates no child Run, wait or outbox.
- [ ] Assert parent failure/cancel/timeout child results are tool results; they do not automatically terminate the parent.

Run:

```bash
/Users/feifei/MAP/.venv-test/bin/python -m pytest \
  backend/tests/test_agent_delegation_runner.py \
  backend/tests/test_runner_tool_cache.py \
  backend/tests/test_runner_loop_engine.py -q
```

Expected: FAIL because `ask_agent_*` still calls `_run_sub_agent` inline and resume re-enters the model loop.

### Step 2: Replace only the ask-agent execution path

- [ ] In the serial tool branch, persist the assistant message and normalized full batch before executing the first call.
- [ ] Keep ordinary tools and handoffs on their current paths.
- [ ] Replace `_run_sub_agent` usage for `ask_agent_*` with `AgentDelegationService.start`.
- [ ] Emit `agent.delegation.created` and `agent.delegation.waiting`, then return `RunOutcome.WAITING` immediately.
- [ ] Do not remove `_run_sub_agent` until all other internal callers are identified and migrated or shown to require it.

### Step 3: Implement exact system resume

- [ ] Accept system resume only when status, positive generation and schema-4 pending batch match the fixed truth table.
- [ ] Load the settled wait by parent Run and original `tool_call_id`.
- [ ] Under the accepted positive-generation lock, transition `waiting_children -> queued -> running` before consuming the wait.
- [ ] Convert its result into the original tool-result shape, append evidence, advance cursor and checkpoint.
- [ ] Continue the remaining saved calls in order, checkpointing after each completion.
- [ ] Clear `pending_tool_batch` only when every original call is complete, then re-enter the model loop.
- [ ] Emit `agent.delegation.resumed` and `agent.delegation.result` with safe identifiers, target reference, status, generation and safe summary only.

### Step 4: Make WAITING a true nonterminal outcome

- [ ] Preserve `RunState` and `pending_tool_batch` on `RunOutcome.WAITING`.
- [ ] Do not set `finished_at` for waiting outcomes.
- [ ] Release sandbox resources, database worker ownership and queue lock in `finally`.
- [ ] Flush child/parent UsageMeter deltas before releasing the Worker.

Run:

```bash
/Users/feifei/MAP/.venv-test/bin/python -m pytest \
  backend/tests/test_agent_delegation_runner.py \
  backend/tests/test_runner_tool_cache.py \
  backend/tests/test_runner_loop_engine.py \
  backend/tests/test_pause_resume_e2e.py -q
```

Expected: PASS with no model re-query and no repeated completed tool.

### Step 5: Document and commit

```bash
git add README.md thor/README.md thor/execution/runner.py thor/runtime/state.py \
  backend/tests/test_agent_delegation_runner.py backend/tests/test_runner_tool_cache.py \
  backend/tests/test_runner_loop_engine.py backend/tests/test_pause_resume_e2e.py
git commit -m "feat(thor): resume exact delegated tool batches"
```

## Task 9: Enforce dispatch generations in queue, Worker and manual resume

**Files:**

- Modify: `thor/scheduling/queue.py`
- Modify: `thor/execution/worker.py`
- Modify: `thor/scheduling/scheduler.py`
- Modify: `thor/platform/api/routes_risk.py`
- Modify: `backend/tests/test_queue_reliability.py`
- Modify: `backend/tests/test_pause_resume_e2e.py`
- Modify: `README.md`
- Modify: `thor/README.md`

### Step 1: Write the truth-table tests first

- [ ] Parameterize every row of the fixed dispatch table for execution kind `run`.
- [ ] Assert initial dispatch accepts only queued generation 0 without either resume flag.
- [ ] Assert manual resume accepts only queued generation 0 with both `resume` and `manual_resume` true.
- [ ] Assert A2A system resume accepts only `waiting_children`, positive exact generation, `resume=true`, `manual_resume=false`, and a valid schema-4 batch.
- [ ] Assert lower, higher, repeated or wrong-mode generations return stale without mutating Run state.
- [ ] Assert a valid parent-resume message that loses the Run lock remains pending for stale-claim retry rather than being acknowledged as stale.
- [ ] Assert WorkflowRun behavior remains unchanged.

Run:

```bash
/Users/feifei/MAP/.venv-test/bin/python -m pytest \
  backend/tests/test_queue_reliability.py \
  backend/tests/test_pause_resume_e2e.py -q
```

Expected: FAIL because Agent Worker currently receives only `resume` and manual resume is Workflow-only.

### Step 2: Carry complete dispatch facts to Agent Worker

- [ ] Extend queue validation so `manual_resume` is legal for both Run and WorkflowRun only when `resume=true` and generation is zero.
- [ ] Pass generation, manual flag, application and workspace into Agent Worker handling.
- [ ] Validate the truth table under a Run lock before executing Runner.
- [ ] Classify invalid combinations as stale/acknowledged, not retryable failures.
- [ ] Run post-lock outbox relay for every handled execution kind after releasing the execution lock.

### Step 3: Repair administrator resume identity

- [ ] Update `_requeue_paused_run` to tenant-scope Run and Session, resolve workspace/application, and enqueue `resume=true`, `manual_resume=true`, generation 0.
- [ ] Keep `routes_risk.py` using this single helper for both direct and tenant-wide unpause paths.
- [ ] Reject missing identity instead of queuing an incomplete message.

### Step 4: Verify queue and Worker behavior

```bash
/Users/feifei/MAP/.venv-test/bin/python -m pytest \
  backend/tests/test_queue_reliability.py \
  backend/tests/test_pause_resume_e2e.py \
  backend/tests/test_execution_dispatch_outbox.py -q
```

Expected: PASS.

### Step 5: Document and commit

```bash
git add README.md thor/README.md thor/scheduling/queue.py thor/execution/worker.py \
  thor/scheduling/scheduler.py thor/platform/api/routes_risk.py \
  backend/tests/test_queue_reliability.py backend/tests/test_pause_resume_e2e.py
git commit -m "feat(thor): fence agent run resume generations"
```

## Task 10: Add waiting-parent cancellation, timeout and recovery

**Files:**

- Modify: `thor/api/routes_run.py`
- Modify: `thor/execution/delegation.py`
- Modify: `thor/execution/waits.py`
- Modify: `thor/scheduling/scheduler.py`
- Modify: `backend/tests/test_agent_delegation_service.py`
- Modify: `backend/tests/test_execution_waits.py`
- Modify: `backend/tests/test_agent_delegation_e2e.py`
- Modify: `README.md`
- Modify: `thor/README.md`

### Step 1: Write failing cancellation and recovery races

- [ ] Cancel a waiting parent and assert its persisted state becomes cancelled before child cancellation is signalled.
- [ ] Assert all active Run waits for that parent become cancelled in the same transaction.
- [ ] Complete the child after parent cancellation and assert no parent resume outbox is created.
- [ ] Time out a wait and assert parent receives a timeout tool result while child terminal state/output remains untouched.
- [ ] Recover a child terminal row whose wait is still active and assert exactly one resume outbox is created.
- [ ] Recover a settled wait missing its resume outbox and assert the same generation is repaired once.
- [ ] Exercise W2W and A2A recovery in one scan and assert each uses its own result mapper.
- [ ] Run concurrent child-finalization and timeout/cancel transactions and assert no deadlock under the prescribed lock order.
- [ ] Assert queued, running, awaiting-approval and paused cancellation behavior remains compatible.

Run:

```bash
/Users/feifei/MAP/.venv-test/bin/python -m pytest \
  backend/tests/test_agent_delegation_service.py \
  backend/tests/test_execution_waits.py \
  backend/tests/test_agent_delegation_e2e.py -q
```

Expected: FAIL because cancellation is Redis-only and recovery is W2W-specific.

### Step 2: Persist cancellation before signalling

- [ ] In the cancel route/service, lock a waiting parent, transition it to cancelled and cancel its active waits in one transaction.
- [ ] Commit before publishing a child cancellation signal.
- [ ] Keep cancellation idempotent and reject tenant-mismatched child facts.
- [ ] Make late child settlement observe the terminal parent/wait and never create resume intent.

### Step 3: Split W2W and A2A recovery paths

- [ ] Keep one scheduler scan but dispatch rows to distinct WorkflowRun and Run recovery functions.
- [ ] For A2A, lock parent Run first and ExecutionWait second by stable wait ID order.
- [ ] Use the same lock order in child finalization, timeout, cancellation and repair paths.
- [ ] Repair only from durable Run/output/wait facts; never infer success from queue delivery.
- [ ] Signal timed-out child cancellation after committing the parent wait result.

### Step 4: Verify recovery and old workflow behavior

```bash
/Users/feifei/MAP/.venv-test/bin/python -m pytest \
  backend/tests/test_agent_delegation_service.py \
  backend/tests/test_agent_delegation_e2e.py \
  backend/tests/test_execution_waits.py \
  backend/tests/test_workflow.py -q
```

Expected: PASS.

### Step 5: Document and commit

```bash
git add README.md thor/README.md thor/api/routes_run.py thor/execution/delegation.py \
  thor/execution/waits.py thor/scheduling/scheduler.py \
  backend/tests/test_agent_delegation_service.py backend/tests/test_execution_waits.py \
  backend/tests/test_agent_delegation_e2e.py
git commit -m "feat(thor): recover and cancel agent delegations"
```

## Task 11: Prove the complete A2A lifecycle and compatibility boundary

**Files:**

- Modify: `backend/tests/test_agent_delegation_e2e.py`
- Modify: `backend/tests/test_agent_delegation_runner.py`
- Modify: `backend/tests/test_agent_workflow_tool.py`
- Modify: `backend/tests/test_workflow_agent_node.py`
- Modify: `README.md`
- Modify: `thor/README.md`

### Step 1: Add end-to-end acceptance cases

- [ ] Start an interactive parent from the shared creation service, execute `ask_agent_*`, observe child Run/Invocation/wait/outbox, execute child, settle wait, resume parent and complete the original tool batch.
- [ ] Assert parent and child share Session/user/application/workspace identity while histories, summaries and memories remain isolated.
- [ ] Assert parent/child Invocation root and parent links are correct and callsite remains stable across retry.
- [ ] Redeliver initial child dispatch, child terminal settlement and parent resume; assert one child, one wait, one immutable output and one effective parent result.
- [ ] Remove a Redis delivery marker after durable outbox creation and assert scheduler/outbox recovery safely republishes the same generation.
- [ ] Simulate process exit immediately after the waiting transaction and immediately after child finalization; run recovery and finish successfully.
- [ ] Execute a child that delegates again within the depth limit and assert a valid multi-level Invocation/Run/Wait tree; reject only when the configured maximum depth is exceeded.
- [ ] Exercise completed, failed, cancelled and timed-out child outcomes.
- [ ] Assert active-quota enforcement includes waiting parents.
- [ ] Assert no new UI page, visible child Message or Commerce change is required.

### Step 2: Add compatibility assertions

- [ ] Confirm `transfer_to_*` remains same-Run.
- [ ] Confirm W2W, Workflow Agent nodes and Agent Workflow tools retain existing behavior.
- [ ] Confirm `agent.tool.start/end` event consumers still receive compatible payloads.
- [ ] Confirm new `agent.delegation.created/waiting/resumed/result` events expose only run/invocation/wait/tool IDs, target reference, generation, status and safe summary.
- [ ] Confirm no code path claims exactly-once handler execution.

Run:

```bash
/Users/feifei/MAP/.venv-test/bin/python -m pytest \
  backend/tests/test_agent_delegation_e2e.py \
  backend/tests/test_agent_delegation_runner.py \
  backend/tests/test_agent_workflow_tool.py \
  backend/tests/test_workflow_agent_node.py \
  backend/tests/test_workflow.py -q
```

Expected: PASS.

### Step 3: Run the broader Agent execution regression

```bash
/Users/feifei/MAP/.venv-test/bin/python -m pytest \
  backend/tests/test_runner_invocation_identity.py \
  backend/tests/test_runner_tool_cache.py \
  backend/tests/test_pause_resume_e2e.py \
  backend/tests/test_runner_memory.py \
  backend/tests/test_runner_signal_events.py \
  backend/tests/test_runner_session_discipline.py \
  backend/tests/test_runner_evidence.py \
  backend/tests/test_runner_loop_engine.py \
  backend/tests/test_runner_paradigm.py \
  backend/tests/test_runner_reliability.py \
  backend/tests/test_statemachine.py -q
```

Expected: PASS with no existing interactive Runner regression.

### Step 4: Document verified scope and commit

- [ ] Update READMEs to distinguish local test evidence from deployment status.
- [ ] State that A2A is implemented; W2A, A2W, group chat, root budget and experience memory remain out of scope.

```bash
git add README.md thor/README.md backend/tests/test_agent_delegation_e2e.py \
  backend/tests/test_agent_delegation_runner.py backend/tests/test_agent_workflow_tool.py \
  backend/tests/test_workflow_agent_node.py
git commit -m "test(thor): verify durable agent delegation lifecycle"
```

## Task 12: Run release gates and record auditable evidence

**Files:**

- Modify: `README.md`
- Modify: `thor/README.md`
- Modify: `thor/docs/system-rsi/progress.md`
- Modify: `thor/docs/system-rsi/task_plan.md`

### Step 1: Run static and migration gates

```bash
python3 thor/scripts/check_alembic_revisions.py
/Users/feifei/MAP/.venv-test/bin/python thor/scripts/t17_migration_release_gate.py
/Users/feifei/MAP/.venv-test/bin/python -m compileall -q thor
git diff --check
```

Expected: one Alembic head at 0214, release gate success, compile success and no whitespace errors.

### Step 2: Run the complete focused suite

```bash
/Users/feifei/MAP/.venv-test/bin/python -m pytest \
  backend/tests/test_agent_delegation_migration_0214.py \
  backend/tests/test_alembic_revision_scan.py \
  backend/tests/test_config.py \
  backend/tests/test_run_quota.py \
  backend/tests/test_run_creation.py \
  backend/tests/test_agent_delegation_service.py \
  backend/tests/test_agent_delegation_runner.py \
  backend/tests/test_agent_delegation_e2e.py \
  backend/tests/test_execution_dispatch_outbox.py \
  backend/tests/test_execution_waits.py \
  backend/tests/test_queue_reliability.py \
  backend/tests/test_runner_invocation_identity.py \
  backend/tests/test_runner_tool_cache.py \
  backend/tests/test_pause_resume_e2e.py \
  backend/tests/test_runner_memory.py \
  backend/tests/test_runner_signal_events.py \
  backend/tests/test_runner_session_discipline.py \
  backend/tests/test_runner_evidence.py \
  backend/tests/test_runner_loop_engine.py \
  backend/tests/test_runner_paradigm.py \
  backend/tests/test_runner_reliability.py \
  backend/tests/test_statemachine.py \
  backend/tests/test_workflow.py \
  backend/tests/test_workflow_agent_node.py \
  backend/tests/test_agent_workflow_tool.py -q
```

Expected: PASS. If a test hangs or fails, record its exact name and output; do not report the feature complete.

### Step 3: Inspect repository boundaries

```bash
git status --short
git diff --name-only origin/main..HEAD
git log --oneline --decorate origin/main..HEAD
```

Expected: changes are limited to Thor runtime, Thor tests, Thor documentation and the mandatory root README; no Commerce files appear.

### Step 4: Record truthful evidence

- [ ] Add exact commands, pass counts, known skips and environment limits to `thor/docs/system-rsi/progress.md`.
- [ ] Mark the A2A implementation slice complete in `task_plan.md` only after every required gate passes.
- [ ] Keep deployment/production validation explicitly unchecked unless a separate authorized production task performs it.
- [ ] Review README capability claims against the final code and test evidence.

### Step 5: Commit the evidence

```bash
git add README.md thor/README.md thor/docs/system-rsi/progress.md thor/docs/system-rsi/task_plan.md
git commit -m "docs(thor): record agent delegation verification"
```

## Plan completion checklist

- [ ] Every approved design section maps to at least one task and one test.
- [ ] Every code/config/test/migration task updates root `README.md` in the same commit.
- [ ] Checkpoint schema 4 resumes the original tool batch without model re-query.
- [ ] Parent, child, wait, Invocation and outbox facts are transactionally durable and idempotent.
- [ ] Child session history, summary, memory and visible messages remain isolated.
- [ ] Initial, manual and system resume messages obey mutually exclusive generation fences.
- [ ] Cancellation, timeout, late result and lost-delivery races cannot revive a terminal parent.
- [ ] W2W and handoff compatibility tests pass.
- [ ] Out-of-scope topology, group chat, budget, experience-memory and frontend work is not introduced.
- [ ] No production/deployment claim is made from local test evidence alone.
