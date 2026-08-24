# Batch 3E 出口验证证据

验证日期：2026-08-23（Asia/Shanghai）
范围：`docs/phase3/batch3E-plan.md` 的出口 8 项，以及 3E0–3E6 全部任务。
本文件是审计记录，不修改 `batch3E-plan.md` 的任务状态。

## 判定口径

- **PASS**：代码契约、边界测试和本地/隔离持久化证据均满足该项；不推断生产运行。
- **PARTIAL**：代码/测试证据存在，但计划要求的真实外部系统、真实训练、真实 Gateway shadow、Doris 或生产灰度证据缺失。
- **FAIL**：已运行的验收证据明确失败。
- **NOT RUN**：本次没有足够证据执行该项。

单元测试中的 fake/injected adapter 只证明编排契约和 fail-closed 行为，不被当作真实训练、真实网关或生产流量证据。

## 统一验证命令

在 `backend/` 目录、Python 3.11.15、`.venv-test` 下：

```text
../.venv-test/bin/python -m pytest -o addopts='' -q \
  tests/test_dataset_registry.py tests/test_dataset_factory.py \
  tests/test_dataset_materializers.py tests/test_dataset_types.py \
  tests/test_dataset_fact_lineage.py tests/test_synthetic_data.py \
  tests/test_distillation.py tests/test_model_registry.py \
  tests/test_model_registry_adapter.py tests/test_model_registry_service.py \
  tests/test_training_models.py tests/test_training_reproducibility.py \
  tests/test_reward_model_pipeline.py
```

结果：**111 passed**（53.62s，2 个既有依赖 warning）。

3E0 metadata Diff/Export 专项（隔离 SQLite）：

```text
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_dataset_metadata.py
```

结果：**5 passed**（56.82s，2 个既有依赖 warning）。覆盖 tenant/env 精确读取、
冻结元数据治理字段、无样本 payload/secret、camelCase 敏感键、URL query
token/signature、Bearer 与带标签秘密脱敏、确定性 Diff、带 schema/checksum
的稳定 metadata Export、显式授权与 draft freeze 硬闸；未连接真实对象存储。

冻结 DatasetVersion governed Parquet 专项（隔离 SQLite + fake object store，真实
PyArrow 读回）：

```text
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_dataset_parquet.py
```

结果：待本轮定向复跑（上轮：**16 passed**，2 个既有依赖 warning）。本轮契约增加：
严格 `ParquetAuthorizationReceipt` 在任何 `SampleContentResolver`/source payload 读取前
精确绑定 request、tenant/env、dataset/version、actor、operation、object key、row count 与
Registry metadata/sample-hash source commitment；deny、伪造或 scope/hash 不匹配 receipt
均为零 resolver 调用、零 put。逐样本 canonical hash 校验后，publisher 对实际持久化
Parquet bytes 回读并核对最终 SHA-256/row count，才记录 inventory；预授权 commitment
不是最终 body hash。fake object-store tamper/readback 失败不返回 inventory receipt。
本次仍未连接本地 MinIO，真实 object-store integration **NOT RUN**，故 3E 保持
**PARTIAL**。

```text
../.venv-test/bin/python -m pytest -o addopts='' -q tests/test_training_lineage.py
```

结果：**5 passed**（10.61s，2 个既有依赖 warning）。

```text
../.venv-test/bin/python -m pytest -o addopts='' -q \
  tests/test_db_boundaries.py tests/test_migrations.py
```

结果：**23 passed**（5.77s，2 个既有依赖 warning）。

Alembic 结构检查：`PYTHONPATH=.. ../.venv-test/bin/python -m alembic heads` → **0149 (head)**；0148 仍是 3E4 Training Platform migration，0149 是后续 Agent Control Plane migration。使用临时 SQLite 文件执行 `stamp 0130` → `upgrade head` → `current`，0145、0146、0147、0148（以及当前 head 的 0149）成功。这证明 3E 新增迁移链在 SQLite 隔离数据库可升级；没有把它外推成 PostgreSQL 生产迁移证据。完整旧链从 base 运行仍受既有 0113 SQLite constraint ALTER 限制，PostgreSQL 本次因本地服务不可用未运行。

## 3E0–3E6 任务逐项核对

| 任务 | 状态 | 已验证内容 | 证据/剩余缺口 |
|---|---|---|---|
| 3E0-1 Dataset Registry 四表 | **PARTIAL** | `Dataset`/`DatasetVersion`/`Split`/`Sample`、13 类型、tenant/env、治理字段、冻结 guard、0145 迁移和 PLATFORM 绑定；新增独立 metadata `read/diff/export` 服务及 frozen governed Parquet publisher，显式 `SampleContentResolver` 读取并校验 payload canonical hash，精确 scope、授权、secret-free、确定性 key/hash 与读回校验 | 真实 MinIO/object storage integration 未运行，故保持 PARTIAL |
| 3E0-2 Factory 管线 | **PASS** | raw→filtering→privacy→dedup→quality→labeling→evaluation→version；确定性 manifest、PII 未知类型 fail-loud、consent 硬闸、冻结写入拒绝 | `test_dataset_factory.py` 全部覆盖；真实 Lake manifest store 未连接 |
| 3E0-3 Leakage/Approval | **PASS** | train/eval/held-out ID 与 content hash 隔离、env 隔离、RSI 可见性、审批后冻结 | `test_dataset_factory.py`、`test_dataset_registry.py`；仅本地数据库证据 |
| 3E1-1 13 类 Dataset schema | **PASS** | 13 类闭集注册、schema version、unknown type/field fail-loud、Tool-use/Planning step action label | `test_dataset_types.py` |
| 3E1-2 首批四类物化 | **PASS** | SFT、Preference（六来源闭集）、Distillation、Regression/hard-example 输入校验与治理继承 | `test_dataset_materializers.py` |
| 3E1-3 fact_training_samples + lineage | **PARTIAL** | PG projection SQL、Dataset→Trajectory lineage 去重/租户隔离通过 | `test_dataset_fact_lineage.py`；只验证 projection/本地 DB，未连接真实 Doris、未完成 PG↔Doris 对账 |
| 3E2-1 Synthetic | **PASS** | Scenario/Task/Adversarial/Failure 四生成器、User/Environment simulator、确定性、tenant/env、六标记、训练用途拒绝 | `test_synthetic_data.py`；生成器是 evaluation-only 契约，未证明线上评估集生产运行 |
| 3E3-1 Registry 八实体/八类型 | **PASS** | 八实体、八 model type、tenant/env/version、复合 scope 约束、secret_ref、部署状态约束、0147 迁移 | `test_model_registry.py`、隔离 SQLite `0130→0147`（随后由 0148/0149 继续升级） |
| 3E3-2 外部模型入册/router 灰度 | **PARTIAL** | JSON import、漂移检测、Registry resolver、Registry 不可用时 JSON fallback、gray-path 测试通过 | `test_model_registry_adapter.py`；没有生产灰度开关全开、真实 provider/router 流量或零漂移对账证据 |
| 3E3-3 Model Eval 准入 | **PASS** | EvalSuite 绑定、required benchmark、passed/evidence/threshold、失败版本保持不可路由 | `test_model_registry_service.py` |
| 3E3-4 Deployment/serving | **PARTIAL** | registered→evaluated→shadow/canary→serving→retired、canary 需 3D experiment、serving 需 routable、自托管 OpenAI-compatible endpoint | `test_model_registry_service.py`；状态机和端点是纯契约，未运行真实 Gateway/new-api serving |
| 3E4-1 Trainer Adapter 双态/元数据 | **PARTIAL** | API/local 双态 descriptor、secret_ref-only（统一拒绝 URL userinfo、敏感 query/fragment、Bearer/tagged raw）、argv + shell=False、7 类 Training metadata、scope/status、0148 迁移；queued Job→queued TrainingRun 原子提交服务保持 Job queued，覆盖幂等/模式冲突和 secret-free view | `test_training_models.py`、`test_training_submission_service.py` 及 3G training-stage 联合测试；仅生成并持久化 descriptor，未真实提交外部 provider、worker 或 GPU 训练 |
| 3E4-2 SFT/Preference 可复现 | **PASS** | scope-bound fingerprint、同 seed+dataset version、指标 threshold、TrainingRun lineage、注入 trainer 编排 | `test_training_reproducibility.py`；没有真实训练重跑，外部执行属于计划边界 |
| 3E5-1 蒸馏窄通路 | **PARTIAL** | teacher→distillation dataset→training request→quality/cost gate→registry→shadow adapter；不达标返回 dataset_ready 且不触发 shadow；幂等 | `test_distillation.py`；全程使用 fake/injected teacher/trainer/registry/gateway，**没有真实训练、真实 Gateway shadow 或真实任务质量/成本证据** |
| 3E5-2 Model/Dataset lineage | **PASS** | ModelVersion→TrainingRun→DatasetVersion→Samples→Trajectory 双向查询、五连问、幂等、租户/env 隔离、cycle-safe | `test_training_lineage.py` 5 passed；本地 lineage DB 证据 |
| 3E6-1 Reward Model 管线 | **PARTIAL** | Preference→Reward Dataset→adapter Training→EvalSuite evidence→versioned reward Registry；consent/chosen≠rejected/lineage/fail-closed；默认不可路由 | `test_reward_model_pipeline.py`（纳入统一命令）；RM adapter/evaluator 是注入边界，**没有真实外部 RM 训练或 GPU/provider 证据**，消费按计划留给 3F |

## Batch 3E 出口 8 项

| # | 出口判据 | 状态 | 证据与结论 |
|---:|---|---|---|
| 1 | 训练环窄通路 ≥1 次：蒸馏模型 Dataset→Training→Registry→Eval→Gateway→shadow 全链 | **PARTIAL** | `test_distillation.py` 证明编排、门禁和证据形状；没有真实外部训练、真实 Gateway shadow、真实任务或生产 lineage 反查 |
| 2 | consent 拦截 100% | **PASS** | Factory preflight 对 shared/tenant/analysis 三种模式 fail-closed；无 consent/absent 与错误 scope 有测试覆盖，统一测试通过 |
| 3 | Dataset Leakage Test 绿 | **PASS** | `assert_no_dataset_leakage` 覆盖 ID/hash、held-out、RSI、env；Factory leakage tests 通过 |
| 4 | 训练可复现 | **PASS** | fingerprint、seed/dataset scope、metric delta threshold 与 ORM lineage tests 通过；仅表示契约级 reproducibility，不表示 GPU 重跑 |
| 5 | 外部模型入册且 router 走 Registry | **PARTIAL** | import/drift/gray/fallback/resolver 测试通过；没有生产灰度全开、真实 router 流量、零漂移对账和 rollback 演练 |
| 6 | 新模型未过基准不可路由 | **PASS** | required benchmark 缺失、失败、threshold/evidence 不满足均 fail-closed；Admission service tests 通过 |
| 7 | 合成数据标记断言 | **PASS** | ORM synthetic marker constraint 与 generator/Factory boundary tests 通过；无标记 synthetic sample 拒绝 |
| 8 | ADR-07/08/14/15/16/17/18 定稿 | **PASS** | 七份 ADR 均有 `Status: Accepted`：`docs/phase3/adr/ADR-{07,08,14,15,16,17,18}-*.md` |

## 剩余阻塞与精确复验命令

以下不是本次测试失败，而是出口要求的真实环境证据尚未具备：

1. **真实训练缺口**：3E4/3E5/3E6 仅有 adapter boundary 和 injected trainer；需要在受控租户/env 使用真实 provider 或外部 GPU worker，保留 TrainingRun、checkpoint、metrics、model version evidence。
2. **真实 Gateway 缺口**：3E5-1/出口 #1 需要真实 Gateway shadow 任务和同 suite 基线质量/单位成本记录；当前 fake Gateway 不能替代。
3. **Registry 生产灰度缺口**：3E3-2/出口 #5 需要生产或等价 staging 的灰度全开、JSON↔Registry 对账为零、fallback/rollback 演练记录。
4. **Doris 缺口**：3E1-3 只有 `fact_training_samples` PG projection SQL 和本地 lineage；需要真实 Doris ingest、查询及 PG↔Doris 对账。
5. **迁移环境缺口**：当前可复验命令如下；本地 PostgreSQL 不可连接，完整历史链不以 SQLite 结果代替 PostgreSQL 证据：

```text
cd backend
PYTHONPATH=.. ../.venv-test/bin/python -m alembic heads
# 期望：0149 (head；0148 为 3E4 Training Platform)

# 使用显式临时 SQLite 文件，避免污染仓库：
audit_tmp=$(mktemp -d)
DATABASE_URL=sqlite:///$audit_tmp/3e.db PYTHONPATH=.. \
  ../.venv-test/bin/python -m alembic stamp 0130
DATABASE_URL=sqlite:///$audit_tmp/3e.db PYTHONPATH=.. \
  ../.venv-test/bin/python -m alembic upgrade head
DATABASE_URL=sqlite:///$audit_tmp/3e.db PYTHONPATH=.. \
  ../.venv-test/bin/python -m alembic current
# 期望：0149 (head；0148 为 3E4 Training Platform)
```

本次还尝试了 `alembic upgrade 0130:head --sql`；0145 使用 `inspect(op.get_bind())`，在 Alembic offline MockConnection 上不能生成 SQL，因此该 offline 模式记为 **NOT RUN/工具限制**，不改迁移实现作为本审计副作用。

结论：3E 的本地契约、边界和隔离迁移证据充分，但因真实训练、Gateway shadow、生产 Registry 灰度、Doris 接入和 PostgreSQL 全链证据缺失，**Batch 3E 出口整体不能签署为全绿；整体判定 PARTIAL**。
