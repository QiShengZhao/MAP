# MAP Phase 3 终态摘要（DRAFT / PARTIAL）

状态：**DRAFT / PARTIAL** · 核对日期：2026-08-24（Asia/Shanghai）

口径说明：**生产环境部署、持续窗口和生产验收不计入本地三期完成度**，在本文中作为独立交付跟踪项保留。本地完成度只按代码、迁移、契约、定向测试和可复验的本地/隔离 evidence 计算。

本文件是三期当前态审计摘要，不是完成声明。`PASS` 只表示该能力的代码契约、定向测试和已声明的本地/隔离证据满足当前边界；不把 fake、SQLite 或单机演练外推为生产证据。`PARTIAL` 表示实现或局部证据存在，但仍缺真实环境、持续窗口、端到端或批次出口。`NOT RUN` 表示本摘要没有可信的实现/验收运行证据。权威范围与目标以 [`plan.md`](./plan.md) 及 [`batch3A-plan.md`](./batch3A-plan.md)–[`batch3J-plan.md`](./batch3J-plan.md) 为准。

## 编号口径

§5 的原始能力清单是 01–40，下面主矩阵严格保留这 40 项。v2.2 后追加的数据中台能力为 41–46（见扩展矩阵），v2.3 又新增了 3J Agent Integration / Control Plane；这些新增项不改写原 40 项，也不意味着三期 DoD 已重新计算或已通过。

## 40 项能力终态矩阵（§5）

| # | 能力 | 状态 | 权威实现 / 测试 / evidence | 精确剩余出口 |
|---:|---|---|---|---|
| 01 | Agent Trajectory Platform | **PARTIAL** | Trajectory archive 与治理代码：[`trajectory_archive.py`](../../agent/intelligence/trajectory_archive.py)；定向测试：[`test_trajectory_archive.py`](../../backend/tests/test_trajectory_archive.py)；3A 事实回填见 [`batch3A-plan.md`](./batch3A-plan.md)。 | 生产持续采集、context/version/Outcome 全字段完整率、查询面、PG↔Lake↔Doris 对账与删除级联需有运行报告。 |
| 02 | Outcome Platform | **PARTIAL** | Settler/resolver：[`outcome/settler.py`](../../agent/intelligence/outcome/settler.py)、[`outcome/resolvers.py`](../../agent/intelligence/outcome/resolvers.py)；[`test_outcome_settler.py`](../../backend/tests/test_outcome_settler.py)；3B 真实链路证据：[`2026-08-17-3b-exit-acceptance.md`](./evidence/2026-08-17-3b-exit-acceptance.md)。 | 各业务域 delayed/business/user/safety/financial 窗口持续结算、≥99% 到期率与生产审计留痕仍需实测。 |
| 03 | Apache Doris Analytics Platform | **PARTIAL** | Doris 结构/管道计划与 3A 真机记录在 [`batch3A-plan.md`](./batch3A-plan.md)；3I 取数契约见 [`batch3I-plan.md`](./batch3I-plan.md)。 | 真实长期运行、P95/吞吐/compaction 稳态、复制/故障恢复、routine-load 存活监控与 PG↔Doris 持续 100% 对账。 |
| 04 | Data Lake / Raw Data Layer | **PARTIAL** | 归档/治理与 Raw exact tenant/env deletion receipt seam；3E publisher 隔离证据见 [`batch3E-verification.md`](./evidence/batch3E-verification.md)。 | Raw 未跑真实 S3/MinIO ACL/readback、跨租户扫描或 durable coordinator；PG 仍缺 env。 |
| 05 | Dataset Factory | **PARTIAL** | 0151 persistent governance/inventory、3E publication evidence 与 Dataset exact object→metadata deletion seam 见 [`batch3H5-deletion-gap-audit.md`](./evidence/batch3H5-deletion-gap-audit.md)。 | Dataset adapter 未运行真实 S3/MinIO ACL；无生产 ledger/coordinator/RLS、跨租户回读或实际训练消费。 |
| 06 | Evaluation Platform | **PARTIAL** | Eval engine/registry：[`eval_registry/service.py`](../../agent/intelligence/eval_registry/service.py)、[`test_eval_registry.py`](../../backend/tests/test_eval_registry.py)、[`test_engine_eval.py`](../../backend/tests/test_engine_eval.py)；3B 真实链路记录见 [`2026-08-17-3b-exit-acceptance.md`](./evidence/2026-08-17-3b-exit-acceptance.md)。 | 生产 EvalRegistry/在线评估持续运行、API/前端长期观测、阈值/背离 kill-switch 与全租户审计仍需部署证据。 |
| 07 | Reward / Feedback Platform | **PARTIAL** | Reward 计算/一致性：[`reward/compute.py`](../../agent/intelligence/reward/compute.py)、[`test_reward_compute.py`](../../backend/tests/test_reward_compute.py)、[`test_reward_consistency.py`](../../backend/tests/test_reward_consistency.py)；3B 真实链路见同一 acceptance evidence。 | 多域真实 Reward 样本、版本化 fact_rewards 持续消费、Preference/RM/策略下游闭环及生产 L-X 审计仍缺。 |
| 08 | Agent Optimization Platform | **PARTIAL** | 统一 Job/各窄通路：[`optimization_job.py`](../../agent/engine/rsi/optimization_job.py)、[`text_path.py`](../../agent/engine/rsi/text_path.py)、[`structure_path.py`](../../agent/engine/rsi/structure_path.py)、[`code_path.py`](../../agent/engine/rsi/code_path.py)；对应 `test_engine_rsi_*` 测试；3C 出口定义见 [`batch3C-plan.md`](./batch3C-plan.md)。 | L-A/B/C/D 各一条真实 gate→shadow/prod 验证、真实 outcome/failure 数据、旧 registry 最终切换及全程 lineage。 |
| 09 | Experiment Platform | **PARTIAL** | Experiment service/rollout/analysis：[`experiment/service.py`](../../agent/intelligence/experiment/service.py)、[`experiment/rollout.py`](../../agent/intelligence/experiment/rollout.py)、[`test_experiment_3d2_execution.py`](../../backend/tests/test_experiment_3d2_execution.py)；只读 3D prod evidence→3G3 check seam 见 [`batch3G3-promotion-authority-adapter-verification.md`](./evidence/batch3G3-promotion-authority-adapter-verification.md)。 | prod 实验 ≥1 次、永久 holdout、guardrail 自动停、Promotion/Rollback 六操作的真实回放与生产 lineage；该 receipt seam 不证明 L4 sim 自动循环。 |
| 10 | Prompt Optimization | **PARTIAL** | [`text_path.py`](../../agent/engine/rsi/text_path.py)、[`test_engine_rsi_text_path.py`](../../backend/tests/test_engine_rsi_text_path.py)。 | 真实 LLM 变体生成、真实数据证据、gate 后 shadow/prod 验证和稳定回滚演练。 |
| 11 | Workflow Optimization | **PARTIAL** | [`batch3C2-workflow-experiment-draft-verification.md`](./evidence/batch3C2-workflow-experiment-draft-verification.md)：本地 `WorkflowOptimizationDraftService` 以真实 canonical held-out gate、时效人审和 SQLite 3D authority 建立 non-serving simulation draft；不是 workflow apply 或 execution。 | 真实 EvalRegistry/外部 evidence authority、PostgreSQL RLS/跨进程唯一约束、runner shadow observation、生产 apply/回滚与跨资源原子事务仍缺。 |
| 12 | Model Routing Optimization | **PARTIAL** | Router、optimizer、serving authority 与 Platform Admin 运维入口：[`model_router_optimizer.py`](../../agent/engine/rsi/model_router_optimizer.py)、[`model_route_rollout.py`](../../backend/app/infra/model_route_rollout.py)、[`routes_rsi.py`](../../backend/app/api/routes_rsi.py)、[`test_model_route_rollout.py`](../../backend/tests/test_model_route_rollout.py)。本地已验证 gate+人工审计与 provider 权重原子落库、Router 读取、幂等版本和 compare-and-set 回滚；客户端不能提交权重。 | 真实 fact_model_calls 供数、provider shadow/prod 流量、成本/延迟持续对账与生产回滚演练。 |
| 13 | Tool Policy Optimization | **PARTIAL** | [`batch3F-tool-policy-optimization-verification.md`](./evidence/batch3F-tool-policy-optimization-verification.md)：offline OPE→canonical held-out gate→review→durable candidate→SQLite 3D simulation draft 的窄 seam；结果明确 non-serving/pending，不训练、不安装工具或启动 router。 | 真实 Dataset Registry/review authority、Doris OPE 数据、trainer/GPU、MinIO/S3、3D execution observation、Gateway/router 与任何生产流量仍缺。 |
| 14 | Memory Optimization | **PARTIAL** | [`batch3C5-memory-rag-optimization-verification.md`](./evidence/batch3C5-memory-rag-optimization-verification.md)：Runner retrieval signal 的 tenant/env scoped 离线 evidence、context budget candidate、canonical held-out gate 和人审后只生成 in-process shadow receipt。 | 外部 relevance/evidence authority、durable OptimizationJob/candidate ledger、动态 ContextStrategy/retrieval 配置注入、真实 shadow 流量与生产 rollback observation 仍缺。 |
| 15 | RAG Optimization | **PARTIAL** | 同一 [`batch3C5-memory-rag-optimization-verification.md`](./evidence/batch3C5-memory-rag-optimization-verification.md) 已验证 retrieval k/threshold/ranking candidate 的 secret-free local replay 与 canonical gate binding；不修改 Runner 或 live retrieval。 | 真实 retrieval source/label authority、持久 candidate lineage、生产 evaluator、动态 k/threshold authority、真实任务 shadow 与生产观测窗口仍缺。 |
| 16 | Agent Policy Optimization | **PARTIAL** | 受限 PolicyPipeline、OPE/EvalRegistry、Signal adapter 与 3D draft submission adapter：[`batch3F-verification.md`](./evidence/batch3F-verification.md)、[`batch3F-signal-adapter-verification.md`](./evidence/batch3F-signal-adapter-verification.md)、[`batch3F-shadow-adapter-verification.md`](./evidence/batch3F-shadow-adapter-verification.md)。后者以 SQLite 真实 `ExperimentService` 创建 draft，但明确 `submitted` 不等于 shadow passed。 | 真实 Doris/Redis Signal、现网 baseline、真实 gate/pacing/OptimizationJob、3D execution observation/流量窗口仍缺；L5 仍必须关闭。 |
| 17 | Synthetic Data Generation | **PARTIAL** | [`synthetic.py`](../../agent/intelligence/dataset/synthetic.py)、[`test_synthetic_data.py`](../../backend/tests/test_synthetic_data.py)；3E 任务与边界见 [`batch3E-plan.md`](./batch3E-plan.md)。 | 四生成器/模拟器的持续场景覆盖、真实评估集运行与 synthetic 标记/删除审计；不得进入训练集的证据需持续保留。 |
| 18 | Training Pipeline | **PARTIAL** | 训练元数据/adapter：[`training_models.py`](../../backend/app/domain/training_models.py)、[`submission_service.py`](../../agent/intelligence/training/submission_service.py)；3E/3G 已验证的 queued TrainingJob/TrainingRun metadata、scope、idempotency 与 trigger adapter 见 [`batch3E-verification.md`](./evidence/batch3E-verification.md)、[`batch3G-verification.md`](./evidence/batch3G-verification.md)。当前只生成或持久化 queued descriptor。 | 外部 provider/worker/GPU、checkpoint/metrics/model artifact 的真实运行与恢复；不能把 queued descriptor 当训练已提交。 |
| 19 | SFT Pipeline | **PARTIAL** | SFT 数据与 reproducibility 契约：[`reproducibility.py`](../../agent/intelligence/training/reproducibility.py)、[`test_training_reproducibility.py`](../../backend/tests/test_training_reproducibility.py)。 | 真实 SFT worker/provider、可复现重跑、Model Eval/Registry/Deployment 闭环。 |
| 20 | Preference Learning | **PARTIAL** | Preference 数据/Reward 相关实现与 [`test_reward_model_pipeline.py`](../../backend/tests/test_reward_model_pipeline.py)；3E 计划见 [`batch3E-plan.md`](./batch3E-plan.md)。 | 真实 chosen/rejected 持续采集、训练消费、偏好模型评估与生产/安全审计。 |
| 21 | Distillation | **PARTIAL** | [`distillation.py`](../../agent/intelligence/dataset/distillation.py)、[`test_distillation.py`](../../backend/tests/test_distillation.py)。 | 真实强模型标注、小模型训练、基线质量/单位成本 ≥10× 对比、真实 Gateway shadow；当前注入 adapter/fake 不能替代。 |
| 22 | Reward Model | **PARTIAL** | [`reward_model/pipeline.py`](../../agent/intelligence/reward_model/pipeline.py)、[`test_reward_model_pipeline.py`](../../backend/tests/test_reward_model_pipeline.py)。 | 真实 RM 训练/provider/GPU、Reward Evaluation、Reward Registry 消费和 3F 下游训练信号。 |
| 23 | RL / Policy Learning Infra | **PARTIAL** | 版本化 contextual bandit、offline OPE、Signal adapter 与 fail-closed shadow submission seam 已有定向/隔离证据：[`batch3F-verification.md`](./evidence/batch3F-verification.md)、[`batch3F-signal-adapter-verification.md`](./evidence/batch3F-signal-adapter-verification.md)。 | 没有 RL worker 或真实训练运行；仍缺 Signal/Doris/Redis 真实供数、现网回滚、真实 gate 与 3D execution observation。 |
| 24 | Model Registry | **PARTIAL** | [`model_registry/service.py`](../../agent/intelligence/model_registry/service.py)、[`test_model_registry.py`](../../backend/tests/test_model_registry.py)、[`test_model_registry_service.py`](../../backend/tests/test_model_registry_service.py)；3H2 有 explicit-injection exact-GET byte SHA-256 authority，见 [`batch3H2-artifact-checksum-verification.md`](./evidence/batch3H2-artifact-checksum-verification.md)。 | 生产 Registry authority、外部模型持续迁移/漂移零对账、RLS/备份/恢复与真实模型 artifact；3H2 fake storage evidence 不代表真实 S3/MinIO、IAM/ACL、Registry admission 或最小权限。 |
| 25 | Model Evaluation | **PARTIAL** | Registry admission/eval 测试：[`test_model_registry_service.py`](../../backend/tests/test_model_registry_service.py)、[`test_eval_regression.py`](../../backend/tests/test_eval_regression.py)。 | 真实模型版本基准集、Regression/quality/cost evidence、未过 gate 不可路由的生产观察。 |
| 26 | Model Deployment | **PARTIAL** | Deployment 状态/服务契约与 Registry→Router serving 读取：[`model_registry/service.py`](../../agent/intelligence/model_registry/service.py)、[`model_registry_adapter.py`](../../backend/app/infra/model_registry_adapter.py)、[`test_model_registry_adapter.py`](../../backend/tests/test_model_registry_adapter.py)。仅 Eval 准入且正权重 serving Deployment 可进入本地路由。 | 真实 new-api/自托管 OpenAI-compatible endpoint、shadow/canary 流量窗口、生产 promotion/rollback 任务与观察证据。 |
| 27 | Online / Offline Evaluation | **PARTIAL** | 离线 engine + continuous eval：[`continuous/eval.py`](../../agent/intelligence/continuous/eval.py)、[`test_continuous_eval.py`](../../backend/tests/test_continuous_eval.py)、[`test_engine_eval.py`](../../backend/tests/test_engine_eval.py)。 | 在线 prod 任务、连续调度/告警、离线与线上指标一致性窗口。 |
| 28 | Canary / A-B / Shadow | **PARTIAL** | [`experiment/shadow.py`](../../agent/intelligence/experiment/shadow.py)、[`experiment/analysis.py`](../../agent/intelligence/experiment/analysis.py)、[`test_experiment_3d2_execution.py`](../../backend/tests/test_experiment_3d2_execution.py)；policy→3D draft 接线及 strict receipt/review 见 [`batch3F-shadow-adapter-verification.md`](./evidence/batch3F-shadow-adapter-verification.md)。 | 真实流量 holdout/canary/A-B/MAB、guardrail 自动停、Promotion/Rollback 可回放；draft submission 不是 execution 或通过。 |
| 29 | Drift Detection | **PARTIAL** | [`eval_registry/divergence.py`](../../agent/intelligence/eval_registry/divergence.py)、[`test_eval_divergence.py`](../../backend/tests/test_eval_divergence.py)。 | 九类 drift 在真实 Doris 窗口计算、告警订阅、触发 Eval/Candidate/Retrain 的生产闭环。 |
| 30 | Regression Detection | **PARTIAL** | [`eval_registry/regression.py`](../../agent/intelligence/eval_registry/regression.py)、[`test_eval_regression.py`](../../backend/tests/test_eval_regression.py)。 | 长期基线、在线/离线样本量地板、定期任务真实运行及回退报告。 |
| 31 | Data Governance | **PARTIAL** | 四层 strict layer receipt→durable ledger 的隔离状态机，以及 Raw/Dataset exact seams，见 [`batch3H5-deletion-gap-audit.md`](./evidence/batch3H5-deletion-gap-audit.md)。 | 无生产 coordinator；PG 仍缺 env，Doris 固定表仍有 env gap，Raw/Dataset 未跑真实 S3 ACL，且缺 RLS/跨租户回读。 |
| 32 | Dataset Lineage | **PARTIAL** | [`dataset/lineage.py`](../../agent/intelligence/dataset/lineage.py)、[`test_dataset_fact_lineage.py`](../../backend/tests/test_dataset_fact_lineage.py)、[`test_training_lineage.py`](../../backend/tests/test_training_lineage.py)。 | 真实 Lake/Doris lineage、五连问生产视图、删除/版本回溯与跨租户 RLS 实测。 |
| 33 | Model Lineage | **PARTIAL** | [`training/lineage.py`](../../agent/intelligence/training/lineage.py)、[`test_training_lineage.py`](../../backend/tests/test_training_lineage.py)。 | 真实训练产物→Eval→Deployment→Runtime→Trajectory 全串、artifact store 与生产回查。 |
| 34 | Agent Version Lineage | **PARTIAL** | 版本模型/迁移：[`test_version_models.py`](../../backend/tests/test_version_models.py)；3A 版本表记录见 [`batch3A-plan.md`](./batch3A-plan.md)。 | 所有 Agent/Workflow/Skill/Playbook 生产写路径无旁路、回滚与五连问实测。 |
| 35 | Cost Intelligence | **PARTIAL** | cost/latency optimizer：[`cost_latency_optimizer.py`](../../agent/engine/rsi/cost_latency_optimizer.py)、latency boundary [`test_engine_eval_latency.py`](../../backend/tests/test_engine_eval_latency.py)、3C scope [`batch3C-plan.md`](./batch3C-plan.md)。 | step→run→tenant→platform 四级真实对账，Judge/训练/实验成本拆分与异常告警。 |
| 36 | Self-Improvement Governance | **PASS** | Protected Core/L-X guard、pacing、rollback：[`guard.py`](../../agent/engine/rsi/guard.py)、[`test_engine_rsi_guard.py`](../../backend/tests/test_engine_rsi_guard.py)、[`test_engine_rsi_pacing.py`](../../backend/tests/test_engine_rsi_pacing.py)。 | 仍需 3H 生产审计、删除/跨租户扫描和长期告警观察；本项不等于双闭环已完成。 |
| 37 | Human Feedback | **PARTIAL** | 标注/反馈与 preference pipeline：[`test_continuous_training.py`](../../backend/tests/test_continuous_training.py)、[`test_reward_model_pipeline.py`](../../backend/tests/test_reward_model_pipeline.py)；3B 计划见 [`batch3B-plan.md`](./batch3B-plan.md)。 | 标注质量/过期回收定时器、持续生产反馈量、审计与 Preference/RM 真实消费。 |
| 38 | Failure Mining | **PARTIAL** | [`eval_registry/hard_examples.py`](../../agent/intelligence/eval_registry/hard_examples.py)、[`test_eval_registry.py`](../../backend/tests/test_eval_registry.py)、3B acceptance evidence。 | 多源真实失败流、聚类稳定性、LLM 辅助成本/降级、Failure→Candidate 生产回放。 |
| 39 | Hard Example Mining | **PARTIAL** | Hard-example promotion 与 [`test_eval_registry.py`](../../backend/tests/test_eval_registry.py)；3E dataset materializer tests。 | 真实失败簇自动进入 Regression Dataset、治理字段/删除级联与后续 Eval 回归闭环。 |
| 40 | Replay / Simulation | **PARTIAL** | Replay/simulator 与 [`test_continuous_eval.py`](../../backend/tests/test_continuous_eval.py)、[`test_synthetic_data.py`](../../backend/tests/test_synthetic_data.py)；90-day sim 记录由 [`batch3B-plan.md`](./batch3B-plan.md) 引用。 | 场景库持续扩充、在线态对照、90 天新源回归和真实双闭环回放报告。 |

> 注：#35 当前没有独立的 cost optimizer 测试文件，故只引用现存 latency 边界测试与 3C 计划；不把不存在的路径当作证据。其余链接在本仓当前工作树逐一存在。

## 追加能力：数据中台 41–46（v2.2）

| # | 能力 | 状态 | 权威实现 / 测试 / evidence | 精确剩余出口 |
|---:|---|---|---|---|
| 41 | 业务域数据接入与 ODS/DWD/DWS/ADS | **PARTIAL** | [`batch3A-plan.md`](./batch3A-plan.md)、[`batch3I-plan.md`](./batch3I-plan.md)；[`test_analytics_events.py`](../../backend/tests/test_analytics_events.py)。 | 真实持续 pg_sync/routine-load、历史分区/删除传播、生产故障恢复与两周对账。 |
| 42 | 统一指标体系 / Metric Registry | **PARTIAL** | [`test_metric_registry.py`](../../backend/tests/test_metric_registry.py)、[`batch3I-plan.md`](./batch3I-plan.md)。 | 生产指标版本审批、SignalSpec/报表/实验三方同源对账与持续口径变更审计。 |
| 43 | 统一取数服务 / Data API | **PARTIAL** | [`test_analytics_endpoint_migration.py`](../../backend/tests/test_analytics_endpoint_migration.py)、[`batch3I-plan.md`](./batch3I-plan.md)。 | 真实 Doris 集成、P95≤500ms/缓存≤50ms、PG fallback 下线及旁路 grep=0。 |
| 44 | 数据质量监控常态化 | **PARTIAL** | [`test_3i_quality_catalog_reports.py`](../../backend/tests/test_3i_quality_catalog_reports.py)、[`batch3I-plan.md`](./batch3I-plan.md)。 | 真实坏数据注入、告警送达、核心表持续 DQ 趋势与恢复演练。 |
| 45 | 数据资产目录 | **PARTIAL** | [`test_3i_quality_catalog_reports.py`](../../backend/tests/test_3i_quality_catalog_reports.py)、[`batch3I-plan.md`](./batch3I-plan.md)。 | 真实环境资产装载、前后端集成、catalog 只读聚合不取代各 Registry authority。 |
| 46 | 商家标准报表服务 | **PARTIAL** | [`test_3i_quality_catalog_reports.py`](../../backend/tests/test_3i_quality_catalog_reports.py)、[`batch3I-plan.md`](./batch3I-plan.md)。 | 真实 Doris 出数、商家对账、通知链路与两周口径一致性报告。 |

## 追加批次：3J Agent Integration / Control Plane（v2.3）

3J 不是原始 40 项之一。其当前代码/定向证据分散在 [`batch3J-plan.md`](./batch3J-plan.md)、[`batch3J1-3J3-api-verification.md`](./evidence/batch3J1-3J3-api-verification.md)、[`batch3J4-verification.md`](./evidence/batch3J4-verification.md)、[`batch3J8-verification.md`](./evidence/batch3J8-verification.md) 和 [`batch3J8-local-acceptance.md`](./evidence/batch3J8-local-acceptance.md)。

| 3J 能力组 | 状态 | 当前证据 | 精确剩余出口 |
|---|---|---|---|
| 3J0–3J1 Manifest / Capability / Application Registry | **PARTIAL** | [`test_agent_control_plane_contracts.py`](../../backend/tests/test_agent_control_plane_contracts.py)、[`test_control_plane_registry.py`](../../backend/tests/test_control_plane_registry.py)。 | MAPstore 真接入、mock 行业扩展回归、生产版本兼容/停用/回滚与唯一 Authority 架构扫描。 |
| 3J2 DataSource / secret_ref / Connector | **PARTIAL** | [`test_control_plane_data_source_lifecycle.py`](../../backend/tests/test_control_plane_data_source_lifecycle.py)、[`test_agent_control_plane_secret_leakage.py`](../../backend/tests/test_agent_control_plane_secret_leakage.py)、[`batch3J1-3J3-api-verification.md`](./evidence/batch3J1-3J3-api-verification.md)、[`batch3J-connector-test-authority.md`](./evidence/batch3J-connector-test-authority.md)。connector test 缺 authority 时为 501，不伪造连接成功。 | 真实 Secret Manager、连接器 ACL/allowlist、连接测试与第三方响应脱敏生产验证；不得用 secret_ref 以外的裸凭据。 |
| 3J3 Binding / runtime authorization | **PARTIAL** | [`test_control_plane_binding_registry.py`](../../backend/tests/test_control_plane_binding_registry.py)、[`test_control_plane_runtime.py`](../../backend/tests/test_control_plane_runtime.py)、[`test_access_policy_runtime.py`](../../backend/tests/test_access_policy_runtime.py) 与 [`batch3J4-verification.md`](./evidence/batch3J4-verification.md) 的 SQLite revoke/next-call 适配证据。 | 撤销即时生效、跨租户/env/operation scope 生产负测、连接器失败 fail-closed 与回放。 |
| 3J4–3J5 Policy / Health / Audit | **PARTIAL** | [`test_control_plane_policy.py`](../../backend/tests/test_control_plane_policy.py)、[`test_control_plane_health.py`](../../backend/tests/test_control_plane_health.py)、[`batch3J4-verification.md`](./evidence/batch3J4-verification.md)：AccessPolicy/approval receipt/runtime seam 为隔离 SQLite/注入 authority 证据。 | 真实探活/P95/告警/死信、控制面故障缓存降级、真实 PostgreSQL RLS/secret manager 与管理员分权演练。 |
| 3J6–3J7 Console / MAPstore / 行业扩展 | **PARTIAL** | [`agent-console`](../../webfront/apps/agent-console/README.md)、[`test_control_plane_connector_packs.py`](../../backend/tests/test_control_plane_connector_packs.py)。 | Console→API→DataSource→Connector→Binding→调用的真实 MAPstore 链路及 mock MAPquant/MAPindustrial 回归。 |
| 3J8 migration / RLS / 收口 | **PARTIAL** | [`batch3J8-verification.md`](./evidence/batch3J8-verification.md)：17/94 项定向测试通过，但明确未验证真实 PostgreSQL RLS、备份恢复、生产删除级联。 | PostgreSQL RLS 执行效果、独立库备份恢复、删除级联、OpenAPI/runbook/行业指南最终审计。 |

## 三期终验 Definition of Done（3H 出口 8 项）

| # | 终验项 | 当前状态 | 尚缺的可签署证据 |
|---:|---|---|---|
| 1 | plan §20 平台出口指标全绿 | **PARTIAL** | 需逐项给出 Data/Outcome/Eval/Optimization/Experiment/Training/Governance/Lineage 及 3I/3J 指标的真实运行报告。 |
| 2 | 双闭环终验：优化环 prod≥1、训练环 shadow≥1、3G 自动化各≥1 | **PARTIAL** | 当前有局部真实/注入式链路；缺优化环 prod、真实训练 shadow、L4 自动循环三份可反查 lineage 报告。 |
| 3 | 目标规模下 Contract 成立 | **NOT RUN** | 缺亿级轨迹压测、Doris/routine-load/compaction、Data API 并发与性能基线回归报告。 |
| 4 | Kafka ACL 生效、S3 凭据拆分 | **NOT RUN** | 当前基础设施仍有单 broker/PLAINTEXT/单凭据边界；需 KRaft/RF/ACL 与 raw/dataset/model 最小权限越权演练。 |
| 5 | RTO/RPO 实测达标 | **NOT RUN** | 缺 PG、Doris、Lake、Registry 元数据备份恢复演练及 RTO/RPO 实测记录。 |
| 6 | 删除级联四层端到端、跨租户零泄漏 | **PARTIAL** | strict receipt→ledger 隔离状态机及局部 exact seams 已有；缺生产 coordinator、同一租户四层读回、RLS/审计与跨租户扫描。 |
| 7 | Chaos 四场演练完成且 runbook 更新 | **NOT RUN** | 缺消费者宕机、Doris 不可用、训练中断恢复、结算器落后追赶四场 evidence 与 runbook 修订。 |
| 8 | 三期收口文档 + 40 项能力矩阵 | **PASS（文档项）** | 本文件已创建；文档存在不改变 1–7 未通过、也不改变本摘要 DRAFT/PARTIAL 状态。 |

## 真实环境阻塞与不可替代证据

- **PostgreSQL**：需要真实 RLS policy/执行计划、复合租户隔离、备份恢复与删除级联；SQLite/in-memory 只能验证 ORM/服务契约。
- **Doris**：需要长期 FE/BE、routine load 存活、分区/compaction、P95、PG↔Doris 持续对账和故障降级；3I 代码测试不能替代双源窗口。
- **Redis**：需要 HA/故障切换、ACL、stream/pub-sub 重放和告警证据；单实例本地通过不等于生产可用。
- **MinIO/S3**：需要 raw/dataset/model 分桶、最小权限、生命周期读回、版本恢复和按租户删除；fake object store 测试不能替代真实对象存储。
- **Kafka**：当前单 broker/PLAINTEXT 形态不能签署 ACL、RF、KRaft、跨租户 topic 权限；需越权被拒、重放/DLQ 与故障恢复记录。
- **HA/DR**：缺 Doris 副本/FE 上限、PG/Doris/Lake/Registry 备份恢复以及实测 RTO/RPO；不引入 K8s 不等于已有 HA。
- **Chaos**：没有四场故障注入和 runbook evidence，不能把心跳/重试单测当作演练。
- **Provider / GPU worker**：3E4 API/local adapter 当前只生成 descriptor，TrainingJob 与 TrainingRun 保持 `queued`；没有真实 provider、外部 worker、GPU、checkpoint/metrics 运行。
- **Gateway / shadow**：3E5 需要真实 Gateway shadow 任务、同 suite 基线质量与单位成本（目标成本降幅 ≥10×）；fake/injected gateway 不可签署训练环出口。
- **持续观察窗口**：3A 双总线影子、3I SignalSpec 双源/90-day sim、3G L4 自动闭环均需要墙钟窗口，单次本地测试不能替代。

## 本地可复验命令（仅支持契约/隔离证据）

以下命令不会被解释为生产验收；运行前确认使用隔离数据库和测试租户。若某个历史证据文件中的命令引用了不存在路径，以当前工作树 `rg --files` 为准。

```text
cd backend

# 三期 3B–3G 核心边界（不连接真实 provider/GPU/Gateway）
PYTHONPATH=.. ../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_eval_registry.py tests/test_eval_divergence.py \
  tests/test_eval_regression.py tests/test_reward_compute.py \
  tests/test_distillation.py tests/test_training_models.py \
  tests/test_training_reproducibility.py tests/test_training_submission_service.py \
  tests/test_continuous_eval.py tests/test_continuous_training_job_adapter.py

# 3E 数据治理/lineage/训练专项
PYTHONPATH=.. ../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_dataset_factory.py tests/test_dataset_registry.py \
  tests/test_dataset_metadata.py tests/test_dataset_parquet.py \
  tests/test_dataset_fact_lineage.py tests/test_training_lineage.py \
  tests/test_reward_model_pipeline.py

# 3I 数据中台专项
PYTHONPATH=.. ../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_metric_registry.py tests/test_analytics_endpoint_migration.py \
  tests/test_3i_quality_catalog_reports.py

# 3J 控制面边界专项（当前证据明确仍非真实 PostgreSQL RLS/DR）
PYTHONPATH=.. ../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_agent_control_plane_contracts.py \
  tests/test_agent_control_plane_secret_leakage.py \
  tests/test_control_plane_registry.py tests/test_control_plane_binding_registry.py \
  tests/test_control_plane_runtime.py tests/test_control_plane_health.py \
  tests/test_control_plane_data_source_lifecycle.py tests/test_db_boundaries.py

# 迁移/语法边界；不替代真实 PG 迁移、RLS 或恢复演练
PYTHONPATH=.. ../.venv-test/bin/python -m alembic heads
../.venv-test/bin/python -m py_compile \
  app/domain/training_models.py app/domain/agent_control_models.py
```

## 结论

当前可以签署的是：多批次代码契约、定向测试、部分真实/隔离验证和清晰的失败边界；不能签署的是“三期完成”、双闭环生产成立、真实外部训练已提交、3H 全部出口已绿或 3J 生产 RLS/DR 已验证。总体状态保持 **DRAFT / PARTIAL**，直到上述真实环境阻塞和 3H 8 项终验各有可审计 evidence。
