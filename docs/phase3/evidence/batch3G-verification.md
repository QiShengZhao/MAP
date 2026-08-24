# Batch 3G 出口审计证据

验证日期：2026-08-24（Asia/Shanghai）
范围：3G0 Continuous Eval 的真实 EvalRegistry adapter，以及 3G1
data_window→dataset_build→quality_gate 的真实 3E Dataset Registry/Factory
适配；不修改 `batch3G-plan.md` 状态，不把本地 fake/SQLite 证据外推为生产
自动闭环。

## 3G0 定向验证

```text
cd /Users/feifei/MAP/backend
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_continuous_eval_registry.py -k 'compare_and_record_use_suite'
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_continuous_eval_registry.py -k 'record_is_idempotent'
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_continuous_eval_registry.py -k 'scope_and_case or transaction_failure'
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_continuous_eval_registry.py -k 'gate_status or evaluator_reuses or continuous_service_scheduled'
```

分组结果：**7 passed，2 warnings**。

覆盖内容：

- suite key/version、tenant、case membership 和 adapter tenant binding；
- scheduled service → compare/record 的真实接线；
- baseline insufficient/no-regression 语义和回归比较；
- runner `passed` 与 Registry gate 的分离，分数不能伪造 gate；硬失败即使高分也不能写 `gate_passed=True`；
- `EvaluationOutput` 没有 compliance 语义时保守写 `compliance=False`，并保留 `runner_passed` evidence；
- run-key 幂等、payload 冲突 fail-closed；
- A/B/A environment/config 交替不会重复创建 evaluator 版本；
- evaluator/run/result 通过现有 `app.infra.eval_registry_repo` 落库；
- nested transaction 失败无部分 evaluator/run/result 写入。

### 3G0 trigger boundary（本次）

```text
cd /Users/feifei/MAP
.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  backend/tests/test_continuous_eval_trigger.py -k 'not registry_backed_service and not ack_failure'
.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  backend/tests/test_continuous_eval_trigger.py -k 'registry_backed_service or ack_failure'
```

分组结果：**25 passed，2 warnings**。

`agent.intelligence.continuous.eval_trigger` 只消费冻结的
DOMAIN_EVENT_V1-shaped 信封，事件类型固定为 `scheduled_eval` / `drift_eval`。
它要求 event id、tenant/env、suite id/key/version、trigger source/version 与
带时区 occurred_at，且 schema version 只接受整数 `1`（拒绝 bool/其它版本）；
未知字段/类型/env、跨 aggregate/suite id 和 Registry tenant/suite/version
scope 均 fail-loud。适配器复用既有
`ContinuousEvalService` 与 `ContinuousEvalRegistryAdapter`，不创建第二条
评测或消息通道；完整规范化信封（含 schema/trace/aggregate）由 fingerprint
和持久化 trigger lineage 约束，registry 前置 scope 校验在进 runner/写入前
拒绝同 event id 的 lineage mutation。首次稳定 run/result 会由 Registry authority
commit；`ContinuousEvalReport` 只用于驱动/辅助核对，首次 stable report 后仍必须二次
readback Registry receipt，才会 cache/ack。缺少 readback 不 ack、不 cache，也不能让同一
consumer 的后续 delivery 只靠内存 receipt 成功。完全相同的 replay 在新 consumer **和新 SQLite
session** 中只读回同一 secret-free receipt，不重跑 runner，也不新增 run/result。replay authority receipt
必须精确回显 event id、envelope fingerprint、完整 tenant/env/suite scope、稳定 status、
run id 与完整 trigger lineage，缺字段、extra 字段或伪造 scope 均 fail-closed。只有
Registry-backed `no_regression` 或 `insufficient_baseline` 已稳定完成后才调用注入 ack，
authority/registry 暂不可用则 injected retryable nack，event-id payload/lineage 冲突和
伪造 replay receipt、或 committed receipt 与 stable report 的 status/run id 不一致则
non-retryable nack，均不会伪造成功。ack callback 异常被归一成稳定
`ack_failed`，不 nack 已持久化结果；下一次 delivery 从 durable evidence 重放并 ack，
绝不重跑评测。专项覆盖新 session payload mutation 在任何新增 run/result 前冲突，以及
ack 失败后 broker retry（包括同一 consumer）只会在再次 readback 后重放已持久 receipt。
专项也覆盖 fake stable report + 两次 `None` scope 时零 ack/零 cache，以及 credential-shaped
forged replay run id 归一为 non-retryable stable error。receipt/evidence 仅保留稳定的 trigger
event/type/source/version/occurred_at、规范化信封指纹（以及 drift kind），可
回答“为何触发”，不携带裸凭据；event id、source/version/drift kind 都拒绝超长、secret
marker、URL/userinfo。

该 seam **不**启动 Kafka consumer、cron、后台线程或墙钟循环。部署接线必须
显式将既有 `ContinuousEvalService` 的 scope-dedupe window 设为零（event-id
replay 由 trigger boundary + Registry handling），并提供当前 adapter 作为
scope authority；这避免新事件被内存 storm-dedupe 伪装成已持久化结果。

## 3G 组合回归

```text
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_continuous_eval.py tests/test_continuous_eval_registry.py \
  tests/test_continuous_training.py tests/test_continuous_automation.py \
  tests/test_continuous_promotion.py
```

结果：**82 passed，2 warnings，30.44s**。warning 为既有依赖弃用提示和
既有测试的 `pytest.mark.asyncio` 非 async 提示。

## 3G1 pre-job 三阶段验证

```text
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_continuous_training_adapters.py \
  tests/test_dataset_registry.py tests/test_dataset_factory.py
```

结果：**23 passed，2 warnings**（含新增 approval-authority 负例；完整组合回归另见下方命令结果）。

适配器使用现有 `DatasetFactory` 与 `DatasetRepository`，将 data window
样本、manifest、DatasetVersion、train split、sample governance 写入隔离
SQLite；quality gate 校验 tenant/env/task version、consent、quality、
lineage，并在 approve→freeze 前调用注入的 approval authority：只有
`ApprovalEvidence.granted is True`、tenant/env scope 精确匹配且 checker
严格返回 `True` 才能冻结。拒绝、`granted=False` 或 checker 异常均保持
draft，且不产生 approval 记录或 TrainingJob。质量失败保持 draft，
ContinuousTrainingService 不创建 TrainingJob；training/model_eval/shadow/
canary/production 仍未由本适配器实现。Data window 本身仍是注入的 provider
协议；当前没有可诚实声称的真实 Lake/批窗口调度来源，故不外推生产接线。

TrainingJob 的持久化契约已与五种 Continuous Training 触发器对齐：
`manual`、`scheduled`、`threshold`、`drift`、`performance`，并保留
3E4 既有 `evaluation`/`experiment` 兼容值；ORM 与 migration 0148 的
数据库 CHECK 一致。该适配器本身仍不创建 TrainingJob，不能把前置三阶段
证据外推为真实训练任务落库或训练闭环。

## 3G1 training stage 持久化适配验证

```text
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_continuous_training_job_adapter.py
```

结果：**9 passed，2 warnings**。

新增 SQLAlchemy-backed training-stage adapter 只接收 service 已产生的
`quality_gate`/`dataset_build` context，构造时显式绑定
`TrainingConfig`、base model、seed、code version 和 name；严格校验
DatasetVersion 的 tenant/env/task version、frozen 状态与 TrainingConfig
tenant/env。五种触发器均可写入真实 `TrainingJob`，同 job identity + payload
幂等，冲突在 mutation 前拒绝；lineage 只保存 trigger event、dataset/config
和 approval reference，返回值仅为可序列化 secret-free view。集成测试跑真实
`ContinuousTrainingService` 到 training stage 后故意缺少 `model_eval`：报告
诚实为 failed，而已写入的 ORM TrainingJob 保持 queued；没有 trainer/GPU
执行或生产训练证据。

## 3G2 restart-safe automation ledger (local authority evidence)

```text
./.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  backend/tests/test_continuous_automation_ledger.py \
  backend/tests/test_continuous_automation.py
```

结果：**58 passed，2 warnings**（专项；审计后 ledger+automation+promotion+
pacing 联合为 **91 passed，2 warnings**）。新增 `AutomationLedger` 可注入协议、默认
`InMemoryAutomationLedger` 和 Lua-backed `RedisAutomationLedger`：完整
tenant/env/source/version/trigger scope 经过 SHA-256 key；Redis value 仅保留
状态、散列 task/evidence reference 和稳定 reason，不写入 source、metadata、
adapter payload 或 secret。reserve 在 Lua 中原子占用 trigger/estimated spend，
并保守预留本次 CandidateRequest 的 candidate capacity；实际数量在返回后
finalize 时提交（周 candidates/triggers/spend 共享 tenant/env/source/version
budget scope，不按 trigger 分池），因此并发不会 overspend。reservation lease
与 dedupe TTL 分离，过期 dedupe 仍计入 usage 且 snapshot 不复活。
共享 fakeredis 的两个独立 service 仅一个创建 candidate/experiment，authority
异常、无效 decision 和未知 reason 均 fail closed。复核补齐零秒 post-completion
dedupe 的 single-flight lease（完成后删除 snapshot）、malformed Redis pending record
fail-closed、bool/negative completion count 保留 pending capacity、以及 granted/rejected
decision 的 bool/NaN/unknown-reason 严格校验；late finalize 仍只提交 usage，绝不复活
过期 dedupe snapshot。

该证据仍为 **PARTIAL**：fakeredis 仅验证 Redis/Lua 契约，不是生产 Redis；尚
无真实 OptimizationJob、Experiment service authority、scheduler/drift
subscription、真实 Redis 运维/故障演练或生产 candidate/experiment 记录。

## 任务与出口判定

| 范围 | 状态 | 证据 | 尚缺证据 |
|---|---|---|---|
| 3G0-1 EvalRegistry adapter / trigger boundary | **PARTIAL** | 现有 EvalRegistry ORM/repository 的隔离 SQLite 写入、读回、幂等、scope/case/事务负例通过；冻结 scheduled/drift event 信封、前置 scope、durable replay-conflict、防泄漏 lineage 与 injected ack/nack 的专项/真实 registry 联合测试通过 | 真实 suite cron、3D drift 订阅、Kafka ACL/消费组/重放演练、生产运行记录和自动告警传输 |
| 3G1 Continuous Training | **PARTIAL** | pre-job 三阶段已接现有 3E Dataset Factory/Registry；training stage 已通过独立 SQLAlchemy adapter 落真实 queued TrainingJob，五触发器、幂等、scope/freeze/config/lineage 负例和缺 model_eval 的诚实失败通过 | 本任务未实现真实 trainer/model eval/shadow/canary/production；无真实五触发器生产执行和训练闭环 |
| 3G2 Auto Candidate/Experiment | **PARTIAL** | 注入式 restart-safe ledger、Redis Lua/fakeredis 并发、scope/hash/TTL/fail-closed 专项测试通过 | fakeredis 不是生产 Redis；无真实 OptimizationJob、Experiment authority、scheduler/drift subscription 和生产记录 |
| 3G3 Controlled Auto Promotion | **PARTIAL** | 只读 3D receipt/check adapter：[`batch3G3-promotion-authority-adapter-verification.md`](./batch3G3-promotion-authority-adapter-verification.md)。prod `for_promotion` 与独立 sim `for_sim_promotion` evidence 分字段、分 env 校验；revision、scope、candidate version、`verdict == "passed"`、unknown kind 与 stopped 均 fail-closed。sim receipt 可到达 injected strict promotion port；prod 自动仍 `prod_auto_disabled`。 | **L4 sim 白名单自动循环仍 NOT RUN**：没有外部白名单/scope authority、真实 deployment/rollback、approval authority、持续观察窗或流量证据。 |

## ADR / operational boundary

`docs/phase3/adr/ADR-19-continuous-eval-registry-boundary.md` 为 Accepted，
仅确认已决的 authority、scope、幂等和事务边界。真实 scheduler/drift
subscription、生产 EvalRegistry 运行、L4 自动闭环和 L5 启用仍为 **PARTIAL**
或 **NOT RUN**，不得用本地 SQLite/单测冒充生产出口。
