# Batch 3F → 3D Policy Shadow Adapter（PARTIAL）

验证日期：2026-08-24（Asia/Shanghai）
范围：gate 已通过的 contextual-policy artifact 到既有 3D Experiment
Service 的窄提交边界。

## 已交付

`agent/intelligence/policy/shadow_adapter.py` 提供：

- `PolicyShadowAdapter`：可直接注入既有 `PolicyPipeline` 的 shadow adapter。
  它仅构造并提交 `simulation`/`shadow` experiment 描述，绝不启动
  serving、router、canary 或 production rollout。
- `ExperimentServiceShadowAuthority`：使用既有
  `agent.intelligence.experiment.service.create_experiment()` 建立 3D
  `draft`，没有新增 experiment 表、assignment、ledger 或执行器。
- 完整的 request/receipt identity：tenant、env、candidate、policy version、
  idempotency key、suite id/key、lineage id、replay fingerprint、mode，以及
  approval ref/approver identity/role/review time（sim 四字段固定为空）。3D
  的当前 schema 尚无这些 policy 字段，适配器将其作为 authority-owned
  `traffic_policy.shadow_submission` 保存，并在每次读取/重试时逐字段复核。
- idempotency key 映射为既有 `experiments(tenant_id, env, name)` 的确定性
  name；同 identity 重放回同一 draft，任何同 key 的 candidate/version/
  suite/lineage mutation 都在新写入前拒绝。
- Mapping authority receipt 必须是冻结的精确字段集（含 `status`）；extra 或
  missing field 一律拒绝，且必须含 experiment id、严格匹配上述
  scope/mode/identity。authority 缺失、异常、错误或不完整回执统一返回稳定的 fail-closed reason，
  不回显 caller 或 authority 的原始异常。
- `prod` 绝不自动提交：因为现有 3D contract 没有 automatic-prod-shadow
  approval 字段，必须注入冻结 schema 的 `ProdShadowReviewAuthority` 人工
  review receipt：`approved is True`、approval ref、approver id、允许角色、
  aware ISO reviewed-at 与完整 request scope；最小审计字段随后写入既有 draft
  envelope/authority receipt。reviewer roles 只能是固定安全集合
  `{platform_admin, tenant_admin}` 的非空 set/frozenset 子集；review receipt
  使用可注入的 aware clock，默认 24h TTL、拒绝超过 5 分钟未来时间，防止陈旧或
  未来 approval replay。没有它时结果为 `prod_shadow_requires_human_review`。
- 成功创建 draft 只返回 `submitted=True, passed=False` /
  `shadow_submitted_pending_observation`。没有 3D execution 的真实
  observation，绝不伪造 shadow passed 或 Pipeline approved。

## 本地验证

执行环境：`/Users/feifei/MAP/.venv-test/bin/python`，工作目录
`/Users/feifei/MAP/backend`。

```text
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_3f_shadow_adapter.py tests/test_policy_pipeline.py \
  tests/test_experiment_3d2_execution.py
```

结果：**36 passed，2 warnings**（其中 shadow adapter 专项 **18 passed**）。

`test_3f_shadow_adapter.py` 使用现有多逻辑库 SQLite fixture 和真实
`OptimizationCandidateRecord`，验证 PolicyPipeline → 适配器 →
`create_experiment()` → 既有 `Experiment` repository 行的实际接线；同时覆盖：

- gate 后提交 simulation draft、candidate/suite/version/lineage exact 和
  `serving_enabled=False`；
- 同 key 重试不新增 experiment；
- 同 key 不同 lineage 在 mutation 前拒绝，原 authority 行不改变；
- 缺 authority、prod 未经人审、approved prod receipt 的既有 draft 读回，及
  authority/review receipt 的错误 scope、伪造角色、missing/extra（secret-shaped）字段
  都 fail closed 且不泄漏错误值。

静态检查：

```text
.venv-test/bin/python -m py_compile \
  agent/intelligence/policy/shadow_adapter.py \
  backend/tests/test_3f_shadow_adapter.py
```

## 真实 shadow 缺口

本证据只证明 SQLite 上既有 Experiment Service 的 description/draft
integration，仍为 **PARTIAL**。当前 3D 服务没有 policy idempotency、suite、
version、lineage 或人工 prod review 的一等列，故适配器以严格 envelope 和
receipt seam 保存/校验它们；也没有真实 traffic runner、prod/staging shadow
decision、outcome、observation window、holdout execution 或连续流量证据。
因此本次不会把 submission 称为 shadow 通过，也不会触发 canary/prod。
