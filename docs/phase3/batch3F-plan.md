# 三期批次 3F · Policy Learning（任务级实施计划）

日期：2026-08-16 · 状态：**预拆解 v1**（开工前按当时实测回填 §0——本批次距今最远，届时必须重估任务表）
周期：**6 周** · 工作量约 **22 人日** · 需约 **0.8 人并行**
上游：`docs/phase3/plan.md` §19.6/§11.6 · 输入文档 §13（Process Reward）/§23/§24 · 3E（RM 管线/Dataset 类型）/3C4（bandit 数据）

> 前置：3E 出口全绿（RM Registry 有首个版本；Tool-use/Planning Dataset 类型 schema 已定）；3D Experiment Service 可用（策略产物走 shadow）。
> 输入文档 §24 边界照抄：**针对 Tool Selection / Model Selection / Routing / Planning / Workflow Decision 的受限策略学习，不训练通用 Foundation Model。**

---

## §0 现状（预期基线，开工前实测复核）

| 领域 | 3E 末预期 | 本批次要补 |
|---|---|---|
| RL 基建 | 零（三期至此仍无 RL 代码）；bandit 决策数据已随 3C4-1 落 fact | 3F0 |
| Process Reward | 契约已定（3B3-3），无消费方 | 3F2 |
| RM | 首版在 Registry（3E6），未被任何优化器消费 | 3F1/3F2 |
| 策略数据 | Tool-use/Planning Dataset schema 已定（3E1-1 钩子），未物化 | 3F1 |

## §1 准入判据

| 类 | 判据 | 任务 |
|---|---|---|
| 能力兑现 | 输入文档 §24「至少一条可运行的受限路径」 | 3F1 |
| 数据在采 | bandit arm/reward 数据已积累 ≥ 一个观测周期 | 开工检查 |

---

## §2 任务

| 组 | ID | 内容 | 预估 |
|---|---|---|---|
| 3F0 RL 基建 | 3F0-1 | 🔶 离线策略评估框架（OPE：importance sampling 基线方法；策略=可版本化 Candidate 的一种，走 OptimizationJob） | 4d |
| | 3F0-2 | contextual bandit 框架（特征来自 Signal 层 Doris/Redis 双层；bandit 状态版本化可回滚） | 3d |
| 3F1 受限路径 | 3F1-1 | 🔶 受限路径一条（**Tool Selection 或 Routing 二选一**，开工时按数据充足度定）：bandit→contextual bandit→离线 RL 渐进；产物 = 策略 Candidate → gate → shadow（3D 通道） | 6d |
| | 3F1-2 | Tool-use / Planning Dataset 首次物化（3E1-1 schema，供策略训练与后续迭代） | 3d |
| 3F2 Process Reward | 3F2-1 | Process Reward 落地：step 级 reward（RM 或规则）标注轨迹，进策略训练信号；RM 消费接口打通（3E6 同构钩子） | 3d |
| 3F3 验证 | 3F3-1 | 策略产物 shadow 验证 + 与现网 ε-greedy 对照报告（不切换 serving 除非实验通过） | 3d |

**TASK 3F1-1 §47 要点**：Domain Rules——策略只输出**受限动作空间内的选择**（工具集/模型集内选一），不生成动作；策略 apply = L-A 级参数变更走现有 gate+pacing，不新开权限面。Tests First：OPE 与在线指标一致性抽查；策略回滚（版本表）；触碰 L-X 拦截。Failure Cases：特征缺失时回落现网 ε-greedy（fail-safe 默认策略）。Feature Flag：`POLICY_LEARNING_ENABLED`（默认关）。

## 🪝 后续钩子

| 钩子 | 落在 | 不留的代价 |
|---|---|---|
| 策略 Candidate 与 3G 自动实验兼容（可被 Auto Experiment 引用） | 3F1-1 | 3G 无法自动验证策略迭代 |
| OPE 报告落 EvalRegistry（作 Evaluator 一种） | 3F0-1 | 策略评估游离在 eval 体系外，背离监控盲区 |

## 排期

```
周1   开工检查（数据充足度→定 3F1 路径）· 3F0-1
周2   3F0-2 · 3F1-2 起
周3-4 3F1-1
周5   3F2-1
周6   3F3-1 · 验收
```

## 出口验收

| # | 验收项 | 怎么验 |
|---|---|---|
| 1 | 一个策略学习产物过 gate 进 shadow | Registry/实验记录留痕 |
| 2 | OPE 在 EvalRegistry 内 | 策略 EvalRun 存在，背离监控覆盖 |
| 3 | 策略可回滚、fail-safe 回落验证 | 测试 + 演练 |
| 4 | 不触通用模型训练边界 | 无 base model 全参训练任务（审计） |

## 风险

| 风险 | 缓解 |
|---|---|
| 🔴 数据量不足以离线 RL | 渐进路线：contextual bandit 即为合格产出，离线 RL 顺延不硬上 |
| 🟠 OPE 高估策略 | shadow 对照强制；实验通过才切换（3D 纪律） |

## 明确不做

通用 Foundation Model 训练（§24 边界）；多 agent 联合策略（Meta-learning，§17 未来扩展）；在线 RL 直接更新生产策略（一律离线→shadow→实验）。

🔴 契约表达不了的，记录进 ADR 待决项，不改契约。
