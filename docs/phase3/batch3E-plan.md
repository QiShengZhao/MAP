# 三期批次 3E · Dataset & Training Platform（任务级实施计划）

日期：2026-08-16 · 状态：**预拆解 v1**（开工前按当时实测回填 §0）
周期：**10 周** · 工作量约 **53 人日** · 需约 **1.1 人并行** · **3B 结束后可与 3C/3D 并行开工**
上游：`docs/phase3/plan.md` §19.5/§11/§12 · 输入文档 §14/§15/§19–§23/§25/§26/§34
承载能力：05/17/18/19/20/21/22（部分）/24/25/26/32/33（§45 的 3E 清单 + Model Registry 三项，plan §19.5 显式归置）

> 前置：3A（治理字段/consent/Lake 分桶）+ 3B（Reward/Preference 池/EvalRegistry）出口全绿。
> **本批次末 = 训练环（plan §20 第二环）窄通路验收点。**

---

## §0 现状（实测，2026-08-16 基线）

| 领域 | 现状 | 要补的缺口 |
|---|---|---|
| Dataset | 零（grep 仅注释）；上游就绪：轨迹归档（Parquet，3A3-2）+ Preference 池（3B5-3）+ hard example 清单（3B4-3） | 3E0/3E1 |
| Synthetic | 零生成器；仿真器两个（commerce）+ SEO 仿真器已入库 | 3E2 |
| Model Registry | 零；模型 = `MODEL_PROVIDERS_JSON` 字符串配置 + `AgentDef.model` 字段 | 3E3 |
| serving | model_router 生产级（熔断/成本/failover/租户白名单）——Registry 只需在其上加版本解析 | 3E3 复用 |
| 训练 | requirements 无 torch/transformers/trl；无 GPU 基建；轨迹管道 docstring 明写「只建管道不训练」 | 3E4/3E5 |
| 治理 | consent/治理字段 3A 已落；Dataset 构建期硬闸未存在 | 3E0 |
| RM | 零；Preference 数据 3B 起在采 | 3E6 |

## §1 准入判据

| 类 | 判据 | 任务 |
|---|---|---|
| 闭环收口 | 训练环（§20 第二环）全部环节在本批次 | 全组 |
| 治理硬闸 | 无 consent 过滤的 Dataset Factory 一旦跑起来就是合规事故 | 3E0-2 最先 |
| 单位经济 | 蒸馏是 L-E 的正确期待（能力下沉、成本降 10×），可客观验收 | 3E5 |

---

## §2 组 3E0 · Dataset Registry 与 Factory 管线

| ID | 内容 | 预估 |
|---|---|---|
| 3E0-1 | 🔶 Dataset Registry 四表（Dataset/DatasetVersion/Split/Sample 元数据；数据体 Parquet 在 `map-datasets`；Registry = Dataset metadata authority，ADR-07/08）；八项能力全落：Lineage/Version/Diff/Split/Quality Score/Policy/Retention/Export（输入文档 §14） | 4d |
| 3E0-2 | 🔶 Factory 管线：Raw→Filtering→**Privacy（PII 脱敏，redaction_version 落 sample）**→Dedup→Quality→Labeling→Evaluation→Version 冻结；每步产 manifest；**consent 过滤硬闸**（非 shared_models 同意的样本进共享集 = 构建失败） | 4d |
| 3E0-3 | Dataset Leakage Test 套件（train/eval split 无交集；held-out 对 RSI 不可见；sim/prod 不混——env 断言）+ Dataset Approval（冻结前人审） | 2d |

**TASK 3E0-2 §47 要点**：Domain Rules——Sample 十二治理字段（§34）必填校验；`source=synthetic` 六字段标记断言（§15）；历史无 consent 数据（`consent_scope=absent`）**只能进租户自有分析，不入任何训练集**。Tests First：consent 拦截 100%；脱敏不可逆抽查；同输入重跑 manifest 一致（管线确定性）。Failure Cases：脱敏器对未知 PII 类型 fail-loud；冻结版本不可变（写入拒绝）。

## §3 组 3E1 · 数据集类型与首批物化

| ID | 内容 | 预估 |
|---|---|---|
| 3E1-1 | 13 类 Dataset 类型全部注册（§14 清单：SFT/Preference/Tool-use/Planning/Agent Trajectory/Failure/Hard Example/Evaluation/Regression/Reward/RAG/Synthetic/Distillation）——类型即 schema 模板，未物化的类型也有定义 | 2d |
| 3E1-2 | 首批物化四类：**SFT**（成功轨迹+人工修正，§20 数据口径）· **Preference**（chosen/rejected 六来源，§21：驳回样本+hit/miss 结算对先行）· **Distillation**（强模型标注）· **Regression**（3B4 hard example 迁入） | 5d |
| 3E1-3 | fact_training_samples 接入（3A 空表启用）+ Dataset→Trajectory lineage 边落库 | 1d |

## §4 组 3E2 · Synthetic Data

| ID | 内容 | 预估 |
|---|---|---|
| 3E2-1 | 四生成器（Scenario/Task/Adversarial/Failure Generator）+ User/Environment Simulator 接入（§15 清单；仿真器已有，缺生成端）；**先供 Eval 集扩充**（Adversarial Eval 场景），不进训练集 | 4d |

约定：六字段标记（source=synthetic/generator_model/generator_version/generation_prompt/generation_time/quality_score）构建期断言；合成进训练集需 3E 末单独决策（plan §11 边界）。

## §5 组 3E3 · Model Registry 与 Deployment

| ID | 内容 | 预估 |
|---|---|---|
| 3E3-1 | 🔶 Registry 八实体（Model/ModelVersion/ModelArtifact/ModelCapability/ModelBenchmark/ModelCost/ModelProvider/ModelDeployment，§25）；八类模型全管（External/Open-weight/Fine-tuned/Distilled/Reward/Embedding/Rerank/Judge）（ADR-17） | 4d |
| 3E3-2 | 外部模型入册：`MODEL_PROVIDERS_JSON`/`MODEL_ALIASES_JSON` 迁为 Registry 数据；model_router 从 Registry 解析（行为不变，配置源切换；灰度开关） | 3d |
| 3E3-3 | Model Eval 准入：新 ModelVersion（含外部升版）过基准 EvalSuite 才进 routing 白名单（Model Regression Test） | 2d |
| 3E3-4 | Deployment：serving 统一经 model_router/new-api；自托管模型挂 OpenAI 兼容端点（ADR-18）；ModelDeployment 状态机（registered→evaluated→shadow→serving→retired） | 2d |

**TASK 3E3-2 §47 要点**：Backward Compat——Registry 不可用时 router 回落 JSON 配置（双源灰度期）；Failure Cases——Registry 与 JSON 配置漂移检测（对账），切换完成后 JSON 转只读。Rollback：关灰度开关回 JSON 源。

## §6 组 3E4 · Trainer Adapter 与可复现训练

| ID | 内容 | 预估 |
|---|---|---|
| 3E4-1 | 🔶 Trainer Adapter 双态（ADR-14/15/16）：`api` 态（provider 微调 API）+ `local` 态（租 GPU + LoRA 脚本入仓、执行在外）；TrainingJob/Config/Run/Checkpoint/Metric 元数据全套（§19 八实体） | 4d |
| 3E4-2 | SFT/Preference 管线至「可复现」：base_model/dataset_version/training_config/seed/checkpoint/metrics/code_version 全记录（§20）；Training Reproducibility Test（同 seed+dataset_version 重跑指标差 < 阈值） | 3d |

## §7 组 3E5 · 蒸馏窄通路（训练环打穿点）

| ID | 内容 | 预估 |
|---|---|---|
| 3E5-1 | 🔶 蒸馏端到端：任务二选一（Intent Classification / Tool Routing，§22 八场景中判定最客观的两个）——强模型标注→Distillation Dataset→小模型训练→Model Eval（对基线：质量不降、成本降幅）→Registry→Gateway 挂载→**shadow 服务真实任务** | 6d |
| 3E5-2 | Model/Dataset Lineage 全串：ModelVersion→TrainingRun→DatasetVersion→Samples→Trajectory 双向反查（§26）+ Observability 视图接入五连问 | 3d |

**TASK 3E5-1 §47 要点**：Acceptance——shadow 质量 ≥ 基线（同 suite 对比）且单位成本 ≤ 基线 1/10（plan §20 指标）；不达标 → 训练环停在「数据集就绪」，数据管道投资仍成立（L-E 正确期待，不算批次失败但记入 evidence）。Feature Flag：蒸馏模型仅 shadow，转 serving 需 3D 实验通道。

## §8 组 3E6 · Reward Model 管线

| ID | 内容 | 预估 |
|---|---|---|
| 3E6-1 | RM 管线（§23）：Preference Data→Reward Dataset→RM Training（Adapter）→Reward Evaluation→RM Registry（模型类别=Reward，版本化）；训练消费在 3F | 4d |

---

## 🪝 后续批次钩子

| 钩子 | 落在 | 不留的代价 |
|---|---|---|
| Tool-use/Planning Dataset 类型 schema 含 step 级动作标签 | 3E1-1 | 3F 策略学习数据格式返工 |
| TrainingJob 含 trigger 字段（manual/scheduled/drift/…五态，§40） | 3E4-1 | 3G continuous training 改表 |
| RM 输出接口与 RewardSpec 计算同构 | 3E6-1 | 3F 换 RM 时 reward 消费方要改 |
| ModelDeployment 状态机含 canary 态 | 3E3-4 | 模型走 3D 实验通道时改状态机 |

## 排期与依赖

```
周1-2   3E0-1..2（consent 硬闸最先）
周3     3E0-3 · 3E1-1
周4-5   3E1-2..3 · 3E2-1
周6     3E3-1..2
周7     3E3-3..4 · 3E4-1
周8     3E4-2 · 3E5-1 起
周9     3E5-1 完 · 3E5-2
周10    3E6-1 · 训练环验收
```

## 出口验收（**本批次末 = 训练环 DoD**）

| # | 验收项 | 怎么验 |
|---|---|---|
| 1 | **训练环窄通路 ≥1 次** | 蒸馏模型：Dataset→Training→Registry→Model Eval→Gateway→shadow 全链留痕，lineage 双向反查 |
| 2 | consent 拦截 100% | 拦截测试 + 无 consent 样本混入演练 |
| 3 | Dataset Leakage Test 绿 | 套件全绿 |
| 4 | 训练可复现 | Reproducibility Test 绿 |
| 5 | 外部模型入册且 router 走 Registry | 对账零漂移；灰度开关全开 |
| 6 | 新模型未过基准不可路由 | Model Regression Test 拦截演练 |
| 7 | 合成数据标记断言 | 无标记合成样本构建失败（测试） |
| 8 | ADR-07/08/14/15/16/17/18 定稿 | 状态=已定案 |

## 风险

| 风险 | 缓解 |
|---|---|
| 🔴 蒸馏效果不达基线 | 任务选判定最客观的分类型；不达标停在数据集就绪（管道投资仍成立），显式记录不硬凑 |
| 🔴 训练数据混入未授权样本 | consent 硬闸 + 构建期断言 + 审计抽查三层 |
| 🟠 GPU 租用成本/排队 | api 态先行打通全链；local 态按需 |
| 🟠 Registry 切换影响生产路由 | 双源灰度 + 对账 + 一键回落 JSON |

## 明确不做（顺延）

Tool-use/Planning 训练执行（数据集先行，训练随 3F 后需求）；合成数据进训练集（需 3E 末单独决策）；RM 消费（3F）；自动重训（3G）；多模型并行训练编排（单 Job 串行够用）。

🔴 契约表达不了的，记录进 ADR 待决项，不改契约。
