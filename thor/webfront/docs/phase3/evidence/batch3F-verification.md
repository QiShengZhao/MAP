# Batch 3F 出口审计证据

验证日期：2026-08-24（Asia/Shanghai）
范围：`docs/phase3/batch3F-plan.md` §2 的 3F0/3F1/3F2/3F3，以及该计划的 4 项出口。
本文件是审计记录；不修改 `batch3F-plan.md` 的任务状态。

## 判定口径

- **PASS**：本地实现、边界测试和所要求的契约证据均满足；不外推真实生产运行。
- **PARTIAL**：代码和测试证据存在，但计划要求的真实外部系统、持久化、生产流量或端到端证据缺失。
- **FAIL**：本次已运行的验收测试明确失败。
- **NOT RUN**：本次没有执行或没有可用的真实环境证据。

注入式/fake adapter 只证明编排契约与 fail-closed 行为，不视为真实 Gate、真实 RM、真实 Doris/Redis Signal 或生产 shadow 证据。

## 统一验证命令

执行环境：`/Users/feifei/MAP/.venv-test/bin/python`，Python 3.11；工作目录 `/Users/feifei/MAP/backend`。

```text
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_policy_ope_bandit.py tests/test_policy_pipeline.py \
  tests/test_policy_datasets.py tests/test_process_reward.py \
  tests/test_3c4_5_6_runner.py tests/test_experiment_3d2_execution.py \
  tests/test_engine_rsi_optimization_job.py \
  tests/test_engine_rsi_optimization_adapters.py \
  tests/test_registry_shadow_compare.py \
  tests/test_structure_shadow_validation.py \
  tests/test_reward_model_pipeline.py tests/test_reward_compute.py \
  tests/test_reward_consistency.py tests/test_reward_registry.py \
  tests/test_engine_reward_contracts.py
```

结果：**209 passed，38 warnings，154.36s**。没有失败。warning 为既有依赖弃用提示和部分测试函数的 `pytest.mark.asyncio` 非 async 提示，不影响本次断言。

本次审计回补专项：

```text
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_policy_ope_bandit.py tests/test_policy_eval_registry.py \
  tests/test_policy_pipeline.py
```

结果：EvalRegistry 既有子集证据保留；本次 bandit/pipeline 语义回补子集 **28 passed，2 warnings**。覆盖默认关闭/环境变量开启、Signal adapter 缺失或异常时的 ε-greedy incumbent 回落、scope/action-space 校验、敏感 feature 名称（大小写/分隔符变体）fail-closed、无 scope 元数据 callable 禁止安全降级和证据脱敏。

本轮 OPE→EvalRegistry 最终专项（固定长度 SHA-256 run key、非门禁 soft score、variance 有限且非负校验）：

```text
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_policy_ope_bandit.py tests/test_policy_eval_registry.py
```

结果：**32 passed，2 warnings，57.14s**。其中 `test_policy_eval_registry.py` **16 passed**；长标识、超界 estimate、NaN/Inf/负 variance 及无新增三表断言均通过。该证据仍只支持本地真实仓储适配，3F 整体保持 PARTIAL。

## 3F0–3F3 任务逐项核对

| 任务 | 状态 | 已验证内容 | 精确缺口 |
|---|---|---|---|
| 3F0-1 OPE | **PARTIAL** | `agent/intelligence/policy/ope.py` 实现 IPS/SNIPS；行为策略 propensity 缺失或越界 fail-loud；tenant/env 隔离；新增 `agent/intelligence/policy/eval_registry.py` 复用 `app.infra.eval_registry_repo` 将 OPE 落成 Evaluator/EvalRun/EvalResult，并保存 env、candidate、policy version、sample/effective sample、IPS/SNIPS、producer CI（无可信 CI 明确记为 unavailable）与 lineage；结果保持非门禁语义（pass_rate/gate/passed/compliance 不冒充通过）；重复 run_key 幂等、payload 冲突、scope、脱敏、原子 repository 失败和读回均由 `tests/test_policy_eval_registry.py` 的隔离 SQLite 覆盖 | 尚无真实生产策略与线上指标一致性抽查；EvalRegistry 适配已具备本地真实仓储证据，但生产环境落库/运行记录仍缺 |
| 3F0-2 contextual bandit | **PARTIAL** | `agent/intelligence/policy/bandit.py` 提供版本化 action 集、SignalFeatureAdapter 协议、确定性 seed、snapshot/rollback、tenant/env、`serving_enabled=False`；adapter 错误与 feature 数据质量错误分型；[Signal adapter evidence](./batch3F-signal-adapter-verification.md) 记录 Redis/Data API 双层 adapter 的 FakeRedis/FakeAuthority 契约验证（17 passed）与严格 scope/脱敏/fail-closed。 | 未连接真实 Redis ACL/HA 或 Data API/Doris，未完成离线/在线 feature 对账；fake authority 不能作为真实 Signal source。 |
| 3F1-1 受限策略路径 | **PARTIAL** | `agent/intelligence/policy/pipeline.py` 串 contextual update→OPE→`OptimizationCandidate`→gate adapter→shadow adapter；action 限定在 bandit actions；candidate evidence/lineage、tenant/env、幂等冲突、数据不足/gate 拒绝/shadow 拒绝均 fail-closed；`POLICY_LEARNING_ENABLED` 默认关闭。[Policy shadow adapter evidence](./batch3F-shadow-adapter-verification.md) 的 SQLite 适配证明 gate 后可经既有 3D `create_experiment()` 创建 strict-receipt 的 shadow/simulation draft；提交始终 pending，绝不伪造 passed。 | pipeline 仍通过注入 `gate_adapter`，没有本地真实 `gate_change()`/pacing/OptimizationJob 记录；没有 3D execution/真实流量 observation。 |
| 3F1-2 Tool-use / Planning Dataset | **PASS** | `agent/intelligence/policy/datasets.py` 复用 3E schema，物化 Tool-use/Planning、tenant/env/consent/split 继承、确定性 sample_id、held-out 隔离、未知 dataset type/tool 和字段错误 fail-loud；`tests/test_policy_datasets.py` 9 项通过 | 本 PASS 仅针对本地物化契约；未运行真实 Lake/批数据装载，未证明生产样本量或训练任务消费 |
| 3F2-1 Process Reward | **PARTIAL** | `agent/intelligence/policy/process_reward.py` 提供 step-level reward、确定性规则 fallback（必须显式开启）、注入 reward model provider、证据/lineage、`training_signals` 和 Tool-use/Planning dataset record；`tests/test_process_reward.py` 11 项通过；RM pipeline 边界测试通过 | `training_signals` 没有接入 3F policy trainer/bandit 的实际训练消费；reward model 仅为注入 provider，未运行真实 RM/模型 Registry 消费；规则 fallback 不是 RM 生产证据 |
| 3F3-1 shadow + ε-greedy 对照 | **PARTIAL** | pipeline 输出 reward/safety/cost/latency、置信区间和样本量，并在 gate 未通过时不调用 shadow；`tests/test_policy_pipeline.py`、`tests/test_experiment_3d2_execution.py` 覆盖对照与 3D 契约。[Policy shadow adapter evidence](./batch3F-shadow-adapter-verification.md) 的 36-pass 联合命令还证明 pipeline→既有 ExperimentService draft、strict authority receipt、prod review 和 idempotency conflict 的 fail-closed 接线。 | incumbent 仍是注入式 callable，未以现有 `ThresholdBandit` 运行真实对照；draft 不是 shadow execution，仍无生产/staging 流量、真实任务 observation 或连续 reward/safety/cost/latency 窗口。 |

## 出口验收

| # | 出口判据 | 状态 | 证据与结论 |
|---:|---|---|---|
| 1 | 一个策略学习产物过 gate 进 shadow | **PARTIAL** | pipeline→3D 的 SQLite 接线已能创建 authority-owned Experiment draft，并严格校验 receipt/scope/idempotency/lineage（见 [Policy shadow adapter evidence](./batch3F-shadow-adapter-verification.md)）；它只证明提交描述，保持 `passed=False`，不能签署“进 shadow”。 |
| 2 | OPE 在 EvalRegistry 内 | **PARTIAL** | 隔离 SQLite 已真实写入并回读 Evaluator/EvalRun/EvalResult；run_key 重复不新增、payload 变化冲突、无支持/非法 propensity 不写通过记录；生产 EvalRegistry 运行与真实策略指标一致性仍缺，故整体不提升为 PASS |
| 3 | 策略可回滚、fail-safe 回落验证 | **PARTIAL** | contextual bandit snapshot/rollback 测试通过；数据不足/gate/shadow 拒绝 fail-closed；学习默认关闭；特征 adapter 缺失/异常会回落注入的 scope/action 受限 ε-greedy incumbent，且不触发 candidate/gate/shadow；安全降级要求显式 tenant/env/actions 元数据，无元数据 callable 拒绝；敏感 feature 名称和数据质量错误仍 fail-loud。真实线上 incumbent、Signal source 和生产流量证据仍缺 |
| 4 | 不触通用模型训练边界 | **PASS** | 3F 实现只处理受限 action policy、OPE、Process Reward 和 dataset signal；未发现通用 Foundation Model 全参训练入口或在线 RL serving；RM trainer 为外部注入边界，未在本批次执行 |

## 未运行/未具备的真实证据

以下项目不是本次测试失败，而是没有真实环境或运行记录，按 **NOT RUN** 记录：

1. **真实 3D shadow**：SQLite 已经通过既有 Experiment Service 创建 draft；但未连接生产 Gateway，未记录真实实验分配、shadow outcome 或 observation window。
2. **真实 Signal source**：双层 adapter 已在 FakeRedis/FakeAuthority 契约中运行；尚未连接真实 Redis/Data API/Doris Signal source，也未做离线/在线特征一致性或 Signal source drift 对账。
3. **真实 ε-greedy 对照**：未用现有 `ThresholdBandit` 产生相同 replay window 的 reward/safety/cost/latency 对照报告；当前 pipeline 测试使用固定 callable baseline。
4. **真实 RM/Process Reward 消费**：未提交 GPU/provider 训练，未证明 RM Registry 版本被策略训练消费，也未产出真实 step reward 训练运行记录。
5. **生产 EvalRegistry 运行**：本地隔离 SQLite 的持久化与回读已执行；尚未在真实生产 repository/策略流量上运行，也没有线上指标一致性抽查。

## 精确收口缺口

若要把本批次从整体 **PARTIAL** 提升为出口可签署，至少需要：

- 将现有 OPE→EvalRegistry adapter 接入真实生产策略流量，并保留 production repository 写入/回读与指标一致性证据；
- 将 3F pipeline gate adapter 接到现有 `gate_change()` 及 pacing/OptimizationJob 记录；
- 将注入的 ε-greedy incumbent 接到真实现网 baseline，并保留 `POLICY_LEARNING_ENABLED`（默认关闭）和 feature-missing 回落的运行证据；
- 实现或接入 Doris/Redis Signal adapter，完成真实 source 对账；
- 用现有 `ThresholdBandit` 生成同 replay window 的 baseline，并记录 reward/safety/cost/latency、置信区间、样本量；
- 在受控 sim/staging 环境完成一次真实 3D shadow，保留 candidate、gate、实验、shadow outcome 和 lineage/evidence；
- 将 Process Reward `training_signals` 接入策略训练消费，保留真实 RM/provider 或明确规则 fallback 的训练运行证据。

结论：本次 **209 项定向测试全部通过**，3F 本地契约和边界实现基本成形；真实生产 EvalRegistry 运行、Doris/Redis Signal、现有 ε-greedy 对照、3D shadow、RM 消费和 fail-safe 回落仍缺，**Batch 3F 整体判定 PARTIAL**。未改 `batch3F-plan.md` 状态。
