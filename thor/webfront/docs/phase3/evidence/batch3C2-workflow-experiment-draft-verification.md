# Batch 3C2-3 → 3D Workflow Experiment Draft Adapter（PARTIAL）

验证日期：2026-08-24（Asia/Shanghai）
范围：Workflow/Planning Optimizer 的已有人审提案，到既有 3D Experiment
Service 的 **draft authority** 唯一窄边界。

## 已交付

`agent/engine/rsi/workflow_experiment_adapter.py` 新增严格 DTO、低层 draft
adapter 及上层 `WorkflowOptimizationDraftService`：

- 输入强制绑定既有 `WorkflowProposal` 的 `workflow_id` / `version`，以及
  tenant、env、candidate、evaluation、idempotency 和 lineage；版本或 proposal
  不匹配在任何 authority 调用前拒绝。
- `WorkflowDraftEvidenceReceipt` 必须带真实、可回放的 `evidence_id`、digest
  （严格 `sha256:<64 lowercase hex>`）与 `replay_ref`，并和
  workflow/version/candidate/evaluation/scope/lineage 逐字段一致；不能用
  proposal 的概述文字代替可回放证据身份。所有 identity/reference 拒绝 URL
  userinfo、敏感 query、Bearer 与 secret/token/password-shaped 输入。
- `WorkflowGateReceipt` 与 `WorkflowHumanReviewReceipt` 都为固定精确字段集：
  需显式 `approved is True`，且 review 强制 who/aware-when/安全角色
  `{platform_admin, tenant_admin}`。review 拒绝超过 5 分钟未来时间及默认 24h
  外的陈旧回执。两个 receipt 均绑定 actual proposal fingerprint、evidence、scope
  和 idempotency。gate receipt 仅可重放同一完整 submission fingerprint，不能
  批准第二个 idempotency slot。低层 adapter 保留该 DTO 是为了校验 3D
  authority envelope；对应用调用方的高层 service **不接收 gate receipt**。
- 所有 mapping receipt 均拒绝 missing/extra/伪造字段；receipt 里的 authority
  输出同样必须逐字段回显全部 binding 与 SHA-256 request fingerprint。
- `WorkflowOptimizationDraftService` 先验证 evidence/review，再构造真实
  `OptimizationJob` 与 PLAYBOOK/L-C `OptimizationCandidate`，调用既有
  `gate_change()`（最终 gate 保持 `include_held_out=True`）。红闸仅把 candidate
  标为 failed/closed，绝不写 Experiment；绿闸才 record evaluation→rank→close，
  用 `ChangeGateReport` 派生内部 gate binding，`persist_job()` 自动落
  OptimizationJob/Candidate 后再调用 3D authority。整个流程不调用
  `mark_applied`、execution、assignment、promotion 或任何 Workflow apply API，
  也不修改 `workflow_path.apply_workflow_change` 的硬绊线。
- service 构造必须显式提供安全的 `evaluation_authority` 与 version，并对完整
  `EvalSuite` 计算确定性 fingerprint：suite identity、baseline/threshold/variance、
  held-out ratio 与实际 selection、case snapshot/assertion/scoring/tags/repeats
  均在内。authority/version、suite fingerprint 及 ranking reward 一并写入
  Candidate preflight fingerprint；同 idempotency 的既有 Job 还核对 kind、closed
  status、objective 与 candidate projection。因此首次 canonical red 不可换 green
  suite/authority 翻成 draft，也不可用改 reward 原地重写历史结果。
- `ExperimentServiceWorkflowDraftAuthority` 已复用现有
  `create_experiment()`：以 tenant/env/idempotency 的 deterministic name 查找
  `Experiment`，将 request/evidence/gate/review/fingerprint 作为专用
  `traffic_policy.workflow_draft_submission` envelope 持久化。第一次只创建
  `simulation` 的 `draft` 与 control/candidate 两个 `serving_enabled=False` /
  `shadow_only=True` variant；同 key 同 payload 可跨新 session 重放，不同 payload
  在新增行前冲突。回放也复核 persisted envelope 和两个 non-serving variant。

## 本地验证

执行环境：`/Users/feifei/MAP/.venv-test/bin/python`，工作目录
`/Users/feifei/MAP/backend`。

```text
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_workflow_experiment_draft_adapter.py \
  tests/test_engine_rsi_workflow_path.py \
  tests/test_experiment_3d2_execution.py
```

定向 adapter TDD 首跑先因模块不存在收集失败；实现后 adapter/service 专项结果为：

```text
26 passed, 2 warnings
```

上述 command 的 workflow/3D 联合回归结果为：

```text
47 passed, 11 warnings
```

专项覆盖完整绑定 draft、同 request 的 gate replay、cross-tenant/candidate/
lineage receipt、缺 receipt、extra secret-shaped field、未批准 gate、不同
idempotency 复用同一 gate，以及 authority 将 draft 伪装成 `running` 的拒绝；还
以真实 SQLite 回读 OptimizationJob/Candidate/Experiment/Variant，验证高层服务的
candidate→真实 held-out gate→review→draft 链、held-out red gate 的零 Experiment、
跨新 service/session 稳定 replay、同 key 不同 evaluation 的写前冲突，以及 digest、
URL userinfo/query、Bearer、非法 review role、过期/未来 review 的写前拒绝。
另覆盖 red-first 后换 green suite/authority version 仍冲突且保持零 Experiment，及
同 key 改 reward 的 Candidate payload 不被原地改写。

## 保持 PARTIAL 的原因

当前 3D `Experiment` 模型仍没有 workflow version、evaluation evidence、gate
receipt 或 human-review receipt 的一等列；这些已在 authority-owned JSON envelope
中严格持久化及 SQLite 回读，但尚未获得 PostgreSQL/RLS、真实 EvalRegistry、并发
跨进程唯一约束、runner shadow observation 或生产 apply 验证。另因现有
`persist_job()` 本身先 commit、3D draft 后 commit，进程在两次 commit 之间失败会留下
closed/unapplied Candidate 而没有 Experiment；retry 安全但尚非跨资源原子事务。故本项
保持 **PARTIAL**，且后续接线不得从此 adapter 绕过 `apply_workflow_change`。
