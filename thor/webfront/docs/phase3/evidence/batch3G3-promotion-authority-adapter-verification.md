# Batch 3G3 read-only 3D Experiment authority adapter

验证日期：2026-08-24（Asia/Shanghai）。执行环境：`.venv-test` Python 3.11。

本轮新增 `ExperimentPromotionAuthority`：它只读既有 3D Experiment repository，
不会创建实验、不会启动 scheduler/线程/Kafka，也不会执行 promotion、rollback 或 deploy。
它从 authority-owned `Experiment`、candidate `Variant` 和 `result` 生成
secret-free `ExperimentPromotionReceipt`，并以 persisted state 的 SHA-256 revision
绑定 experiment ID、tenant、env、candidate ID/version、completed status、sample env 与
promotion eligibility，以及明确的 `verdict == "passed"`。每次检查重读 authority；
revision、scope、candidate arm、verdict 或 stopped 状态变化都 fail closed。result extras
（包括 credential-shaped 值）只影响 revision hash，绝不进入 receipt。approval、scope
authorization、rollback/downgrade 仍由既有 3G3 独立 ports 承担，Experiment receipt
不会替代这些 authority。

本轮保留 `record_result(for_promotion=True)` 的 prod-only 语义，并新增独立的
`for_sim_promotion=True` authority-owned sim evidence：写入
`promotion_evidence_env="sim"`、`sim_promotion_eligible=true` 和
`promotion_eligible=false`。adapter 对 prod 与 sim 严格选择对应字段，任何跨 env
evidence、unknown evidence kind、failed/missing verdict、stopped state 或 version/scope
mismatch 都 fail closed。旧 API 调用保持兼容且不会自行标记 promotion eligible。
这修复了 evidence contract 的错位，但没有提供外部 sim 白名单 authority、部署、回滚或
观察窗口；prod 自动路径仍默认 `prod_auto_disabled`。

TDD 首次执行因 adapter 尚不存在而 collection error；实现后：

```text
.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  backend/tests/test_continuous_promotion.py \
  backend/tests/test_continuous_promotion_experiment_adapter.py \
  backend/tests/test_experiment_3d2_execution.py \
  backend/tests/test_phase3d_operations_drift.py
```

结果：**39 passed，2 warnings**。专项使用 SQLite 创建真实 3D candidate + Experiment，
经 `record_result(..., for_promotion=True)` 取得 authority result，再注入
`ControlledPromotionService.experiment_checker`。prod 有效 receipt 只能令 experiment
check 通过；prod 默认仍返回 `prod_auto_disabled`，且 promotion adapter 断言从未被调用。
独立 sim evidence 可通过同一 checker 并到达注入的严格 receipt promotion port，但不会
执行真实 deploy。forged revision、cross-tenant request、candidate-version mismatch、prod/sim
cross-use、unknown evidence kind、非字符串/failed/missing verdict、非 eligible result 和
stopped（rollback）experiment 均被拒绝。

状态：**PARTIAL**。这是 authority seam 与本地 sim receipt→injected-port 路径，不是
“最小闭环”；没有 L4 sim 白名单全循环、
外部 approval/scope authority、真实 deployment/rollback、scheduler/drift subscription、
Kafka 或生产流量演练。
