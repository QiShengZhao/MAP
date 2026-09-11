# MAP 三期规划 v2：Agent Intelligence & Learning Platform

日期：2026-08-23（v2.3，新增 3J Agent Integration & Control Plane；v2.2 数据中台修订见下）
视角：从 Agent Execution Platform 演进为 **Agent Learning System**
上游：`MAP Phase 3 · Agent Intelligence & Learning Platform.md`（下称「输入文档」，本规划**严格遵循**其 §1–§52 全部要求）、`docs/phase2/plan.md`、`docs/phase2/decisions/topology.md`（T-BIZ4）、`docs/phase2/engine/domain-pack-contracts.md`

> **v1 → v2 变更**：v1 对输入文档做了过多重组（自创批次 3-0、40 项能力压缩合并、Doris 表模型只做一半、差距矩阵三态而非六态、出现「砍范围」表述）。v2 按输入文档严格执行：
> ① 章节顺序 = 输入文档 §52 的执行顺序；② Gap Analysis 用 §48 要求的六态；③ 40 项能力逐项覆盖（§5）；④ Doris 表模型全量设计（§9）；⑤ 基础批次严格采用 §45 的 3A–3H，并按用户授权顺序追加 3I 数据中台、3J Agent 接入控制面；⑥ §44 TDD 矩阵、§46 拆解粒度、§47 任务规格、§49 ADR 全清单、§50 双闭环 DoD、§51 设计原则全部落实。
> 二期规划仅作为**格式惯例**参照（任务编号 `3A0-1`、证据表、批次计划模板），不改变输入文档的任何范围要求。
> **v2.1 → v2.2 变更**：按用户要求（2026-08-17）补充**数据中台**能力（输入文档 §5「Claude 可以继续增加合理能力」的授权范围内）：新增能力 41–46（§3.1b）、§6.5 数据中台架构、批次 **3I**（6 周，与 3B 并行）、ADR-25/26；3A 增组 3A7（业务域 ODS 接入与数仓分层约定）；「不做 BI 产品化」边界改写为「标准报表经 Data API 交付，自助拖拽式 BI 仍不做」。核心原则：**指标口径唯一——agent Signals 与人看的报表同源**（Metric Registry 为口径 Authority）。
> **v2.2 → v2.3 变更**：按用户要求（2026-08-23）新增 **3J Agent Integration & Control Plane**（接在 3I 之后）：Agent 服务新增应用注册、能力契约、数据源、连接器、绑定、策略、健康与审计的统一控制面，并配套独立 Agent 管理端。ERP/Admin 继续分别负责电商业务与平台治理，不复制 Agent Authority；量化、工业及其他行业应用通过 Manifest/Capability/Connector Contract 接入，不能直接读 Agent 或商城数据库。3J 不改变二期四引擎和三期 3B–3I 的执行、评测、实验、训练语义，只补跨应用接入与治理边界。
> **v2 → v2.1 变更**：二期基本完成（F-13..F-30 于 2026-08-16/17 落地）。§2 承接表改为「已收 6 / 仍开 5」两态；§3 矩阵 08/40 行与 C-3 冲突项按新事实修订；引擎-持久层断裂描述收窄（EvidenceRecord/GuardVerdict/ApplyResult 已接线，flag 默认关）；3B 去掉 90 天 sim 补跑（F-25 已有证据）、3C 由「建 L-C/L-D」改为「迁入统一 Job + 接真实数据 + 验证例」并缩至 7 周。**P1–P5 不可追溯项与结算器断点全部维持原判**（2026-08-17 逐项复核仍缺）。

**总纲（输入文档 §2 工程哲学，全盘采用）**

```
宏观：DDD          微观：TDD          数据：Event Driven
智能：Evaluation Driven    优化：Experiment Driven
模型：Data Driven          发布：Gate Driven
```

**范围原则（输入文档 §3/§51，全盘采用）**：三期不做 MVP。Schema、Domain Boundary、Event Contract、Version Contract 与扩展点必须一次设计正确；能力允许 `feature disabled / experimental / beta / shadow only / offline only / admin only`，**不允许**「以后再重新设计数据结构 / trajectory / dataset / model registry / tenant isolation / lineage / evaluation version」。本规划中任何能力的「窄通路 / 灰度关闭」都指**实现深度与启用状态**，不指契约与 Schema——后者全部在三期定稿。

---

# 第一部分 · 审计与差距

## 1. Repository Audit（仓库审计，输入文档 §48/§52 第一步）

审计范围覆盖输入文档 §48 指定清单：`README.md`、`docs/phase1/`、`docs/phase2/`、`backend/`、`agent/`、`services/`、`webfront/`、`docker-compose.yml`、`backend/alembic/versions/`（head `0108`，111 个迁移）、`backend/tests/`（158 文件 / ~1394 例）。三路实测（2026-08-16）：引擎与智能层、数据基础设施、二期批次完成度。关键事实：

**基础设施（输入文档 §4 声称项逐一核验）**

| 输入文档 §4 声称 | 实测 | 证据 |
|---|---|---|
| PostgreSQL/RLS | ✅ 生产级：所有含 tenant_id 表自动 FORCE RLS | `infra/db.py:154`；四逻辑库 `infra/db_bindings.py` |
| Redis | ✅ 缓存/pub-sub/stream/心跳 | `docker-compose.yml:147` |
| Kafka | ✅ 但仅 4 topic（run-events 及其 dlq/json 镜像、risk-metrics），单 broker+ZK、PLAINTEXT 无 ACL | `eventbus/kafka_client.py:14-29`、`config.py:188` |
| Flink | ✅ 但仅 1 个作业（风控 1 分钟窗口 7 指标），无 SQL/CDC/存储 sink | `backend/flink/risk_job.py` |
| MinIO | ✅ 单桶 `agent-artifacts` 混装 artifact/checkpoint/商品图/**轨迹归档** | `infra/object_storage.py`、`platform_services/trajectory_archive.py:38-46` |
| Nacos | ✅ standalone | `docker-compose.yml:171` |
| LLM Gateway | ✅ new-api + 用量回灌 | `docker-compose.yml:115-130` |
| event-relay / audit-writer / risk-consumer | ✅ 各 2 副本，手动 commit + DLQ + 心跳骨架 | `eventbus/{relay,audit,risk}_consumer.py` |

**Agent Runtime（输入文档 §4 声称项核验）**：Multi-Agent/Handoff/Agents-as-Tools/Memory/Skill/Checkpoint/pause-resume 均属实（`execution/runner.py` 746 行、`execution/workflow.py` 1797 行）。Run 链路确实产生 Message/Memory/Artifact/Usage/事件数据——但见 §3 矩阵：这些数据距离 Trajectory/Outcome/Eval/Dataset/Training Signal 还差整个接线层与平台层。

**必须先说破的三个「已有」陷阱**（输入文档 §48：不能因为代码存在某模块就默认它达到生产级）：

1. Kafka/Flink 是**为实时风控与 SSE 建的运行时管道**：`risk-metrics` topic 保留 24h、消费端内存攒批即弃（`risk_consumer.py`），全链路无任何分析型 sink——不存在可用的指标层。
2. 引擎-持久层断裂**已收窄但未闭合**（F-23/24/27/28 后）：`EvidenceRecord` 已接线 runner（F-23）、`GuardVerdict` 有回滚执行器消费（F-24）、`ApplyResult`/pacing 历史已持久化（F-28 `rsi_models`）、`LoopStrategy` 已有范式路由（F-27）。仍无落库路径的：`ChangeGateReport`（gate 结论不留痕——3B EvalRegistry 治）、`ContextStrategy`（拼装策略未接 runner——3C5 治）；且六个引擎旗标已于 2026-08-17 **生产打开且稳定**（phase2-closure.md）——生产行为已切新执行栈，runner 侧改动从此**没有「flag 关着」的兜底**，每改必带回归。契约生产级 ≠ 平台存在，这句话对 Eval/Context 两处仍成立。
3. `decision_outcomes` 表结构生产级但**结算器不存在**——全仓无任何代码写入该表，`settle_at` 无人扫，`feeds_rsi` 永远 False。学习链在源头就是断的。

## 2. Phase 1/2 Architecture Reconstruction（§52 第二步）

```
一期（底座）：多租户 RLS · 队列 · 事件总线 · 沙箱(gVisor/docker/local) · 计费 · 审批 HITL
二期（四引擎 + 电商 X 应用）——**基本完成（2026-08-17 复核）**：
  批次 A–E 全部合入 main（E 已补书面收口 eb3e15e）
  批次 F：F-1..F-30 已落。后半程关键件：L-B/L-C/L-D 三条窄通路（F-13/18/15/29，
    text/structure/code/model_path 四模块全过 change_gate）、证据链接线 runner（F-23）、
    守护指标回滚执行器（F-24）、90 天 sim 无人值守验收含证据（F-25）、
    统一注册表 seal 15/16（F-16/21/26，UNBOUND_TOOLS→1）、循环范式路由 +
    agent 节点统一（F-27/17/22，flag 默认关）、RSI 部署历史持久化（F-28，rsi_models）、
    前端孤儿页接导航 + route-smoke CI + parity plan 收口（F-30）
  域侧：commerce pack + **SEO 证伪域已入库（F-14，提交自证 0 行引擎改动）**、两域仿真器齐备
```

昨日审计列出的 11 项未收口（F遗-1~11），经 F-13..F-30 后 **6 项已收、5 项仍开放**（2026-08-17 逐项复核）：

**已收口**（不再进入三期任务）：

| # | 项 | 收口证据 |
|---|---|---|
| F遗-1 | SEO 证伪域入库 | F-14（`48f3786`，提交自证 0 行引擎改动）；**CI 判据仍缺，并入 F遗-9** |
| F遗-4 | L-C/L-D 窄通路 | F-18/F-15/F-29（`structure_path.py`/`code_path.py` + 域实例 + 真沙箱桥接）；连同 F-13 L-B、F-28 model_path，四层窄通路齐 |
| F遗-7 | Graph×Agent 双向 | F-17/F-22（workflow `NODE_TYPES` 含 agent，统一 agent 节点 + saga ledger + map-reduce F-20）；`WORKFLOW_AGENT_NODE_UNIFIED_RUNNER` **flag 默认关**，灰度并入 F遗-6 |
| F遗-5（主体） | 注册表封口 | F-16/21/26：seal 15/16，`UNBOUND_TOOLS`→1；**残留**：最后 1 个 handler + 旧表弃用切换 |
| 批次 E 收口 | 书面收口 | `eb3e15e` |
| 二期 sim 出口欠账 | 90 天无人值守 + 证据 | F-25（`a8cdf4f`，docs/phase2/evidence/） |

**仍开放**（三期承接，归宿不变）：

| # | 未收口项 | 复核证据（2026-08-17） | 三期归宿 |
|---|---|---|---|
| F遗-2 | **Outcome 结算器缺失** | `DecisionOutcome(` 全仓仅 models.py 类定义，零写入方；scheduler 无 settle job | 3A0（P5，仍是第一断点） |
| F遗-3 | Eval-prod 背离监控缺失 | grep divergence/背离 → 0 | 3B（3C/3D 准入条件） |
| ~~F遗-6′~~ | ~~统一执行的 flags 默认全关~~ **已收口**：六个引擎旗标 2026-08-17 已全部生产打开且稳定（`phase2-closure.md`）；config 默认值仍 False（部署层开启），不改默认值 | — | 已收口 |
| F遗-8 | Eval A/B 层 approval/attribution 自申报 | `eval/runner.py:7` 已知边界原文仍在 | 3B |
| F遗-9 | 引擎不变量 + 「0 行引擎改动」CI 断言缺失 | `ci.yml` grep engine/seo → 0（F-30 只加了 webfront route-smoke） | 3A0 |
| F遗-11 | 两套事件总线未合一 | outbox→Redis（`events.py:106-108`）vs run→Kafka，未变 | 3A（数据平台第一前置） |

**二期正式结项结转（`docs/phase2/decisions/phase2-closure.md`，2026-08-17 用户拍板，commit `15d1ba9`）**——结项验收判定「实体真、指标部分未达」，7 项显式结转三期（归属详见 `parallel-plan.md` §1b）：转-1 Saga 补偿成功率度量（3A5-1 事件 + 3I0 指标）；转-2 生产 Runner 是否已切统一注册表消费——核实（3C6-1 首日）；转-3 RSI 窄通路 prod 验证（3C 出口 #2，待真实流量）；转-4 `human_confirmed` 审计留痕（3C0-1）；转-5 L-X 存储层加固（3C6 新任务 + 3H2 复核）；**转-6 guard_metrics 定时消费器（3A0-8 新增，最先——prod 旗标已开而守护指标靠手动触发，正在裸奔）**；转-7 电商 prod 列指标转持续监控（3I0/3I6 + §20）。

流程债：`docs/phase2/batchF-plan.md` 仍不存在（F-13..F-30 后更有必要只回填事实收口），随 3A 组 0 一并完成。另：AgentDef/WorkflowDef/Skill 版本表复核确认仍缺（`models.py:522-535` 无 version；545/655 的 version 分别是 RunState 乐观锁与风控规则字段）——P4 维持原判。F-28 的 `RsiDeploymentRecord`（`domain/rsi_models.py:18`）是 **RSI 部署/pacing 历史**持久化，不是 Agent 版本表，两者不混。

## 3. Gap Analysis 六态矩阵（输入文档 §48：Existing / Partial / Missing / Conflicting / Deprecated / Planned）

### 3.1 四十项能力逐项（编号 = 输入文档 §5）

| # | 能力 | 状态 | 实测依据（关键证据） | 三期批次 |
|---|---|---|---|---|
| 01 | Agent Trajectory Platform | **Partial** | 归档管道生产级已调度（`trajectory_archive.py`，flag 默认开，`trajectories/{env}/{tenant}/{y}/{m}/{d}/` 分区 NDJSON）；`context_digest` 三字段留空、`decision_id`/`outcome_verdict` 永不回填、无查询层 | 3A |
| 02 | Outcome Platform | **Partial** | `agent_decisions`/`decision_outcomes` 表生产级（`models.py:314-403`）；结算/延迟调度/归因执行全 Missing；唯一写入方为人工驳回端点 | 3A |
| 03 | Apache Doris Analytics Platform | **Missing** | 全仓零存量 | 3A |
| 04 | Data Lake / Raw Data Layer | **Partial** | 轨迹归档分区布局已是雏形；无 Parquet/分桶分层/生命周期 | 3A |
| 05 | Dataset Factory | **Missing** | grep 仅命中注释 | 3E |
| 06 | Evaluation Platform | **Partial** | A/B/C 三层 + change_gate + held-out 引擎级完整（`engine/eval/`）；无持久化/API/回归基线库 | 3B |
| 07 | Reward / Feedback Platform | **Missing** | 无 reward 计算/加权/preference | 3B |
| 08 | Agent Optimization Platform | **Partial** | **L-A/B/C/D 四层窄通路齐**（F-12/13/18/15/29，text/structure/code/model_path 全过 change_gate，L-D 真沙箱桥接）；真实 outcome 数据源仍断（结算器缺）；无统一 OptimizationJob；四层均无 prod/shadow 验证例 | 3C |
| 09 | Experiment Platform | **Missing** | 无实验表/分流/统计；归因三方法仅 Literal 枚举 | 3D |
| 10 | Prompt Optimization | **Partial** | `rsi/text_path.py` 谱系+人审完整，变体生成不调 LLM | 3C |
| 11 | Workflow Optimization | **Missing** | — | 3C |
| 12 | Model Routing Optimization | **Partial** | ε-greedy + EWMA 在线选路生产级（`model_router.py:237-241`）；未 optimizer 化、无离线搜索 | 3C |
| 13 | Tool Policy Optimization | **Missing** | — | 3C |
| 14 | Memory Optimization | **Missing** | Context 策略已可插拔但未接线 | 3C |
| 15 | RAG Optimization | **Missing** | 且无 retrieval 事件信号（memory 检索是普通 tool.call） | 3C（信号前置在 3A） |
| 16 | Agent Policy Optimization | **Missing** | — | 3C/3F |
| 17 | Synthetic Data Generation | **Missing** | 仿真器有、生成器无 | 3E |
| 18 | Training Pipeline | **Missing** | requirements 无 torch/transformers/trl | 3E |
| 19 | SFT Pipeline | **Missing** | — | 3E |
| 20 | Preference Learning | **Missing** | （上游驳回负样本捕获已在采，N3） | 3E |
| 21 | Distillation | **Missing** | 轨迹数据管道按「将来蒸馏」设计（docstring 明写），训练零 | 3E |
| 22 | Reward Model | **Missing** | — | 3E/3F |
| 23 | RL / Policy Learning Infra | **Missing** | — | 3F |
| 24 | Model Registry | **Missing** | 模型 = `MODEL_PROVIDERS_JSON` 字符串配置 | 3E |
| 25 | Model Evaluation | **Missing** | — | 3E |
| 26 | Model Deployment | **Partial** | model_router 熔断/成本/failover/租户白名单生产级；无版本/阶段/部署对象 | 3E |
| 27 | Online / Offline Evaluation | **Partial** | 离线三层引擎级完整；在线 eval Missing | 3B/3G |
| 28 | Canary / A-B / Shadow | **Missing** | shadow 仅日志且 flag 关（`shadow_eval.py`） | 3D |
| 29 | Drift Detection | **Missing** | — | 3D |
| 30 | Regression Detection | **Partial** | held-out 划分 + gate 有；回归基线库/自动检测无 | 3B |
| 31 | Data Governance | **Missing** | PII/redact/retention/consent 全零；唯一已落地治理是 `env` 隔离贯穿四表 | 3A（字段）/3E（流程） |
| 32 | Dataset Lineage | **Missing** | — | 3A（表）/3E（串） |
| 33 | Model Lineage | **Missing** | — | 3E |
| 34 | Agent Version Lineage | **Missing** | `AgentDef` 无版本、`instructions` 就地覆盖即丢（`models.py:522-535`）；WorkflowDef/Skill 同 | 3A |
| 35 | Cost Intelligence | **Partial** | run 级 + Redis 分钟粒度；无 step/model-call 归属 | 3A（字段）/3B（分析） |
| 36 | Self-Improvement Governance | **Existing** | L-X 8 项受保护资源（含 LEVEL_TABLE 自身）、限速硬闸、守护指标、唯一门禁 `Score.gate()`——**继承不重造** | 全程 |
| 37 | Human Feedback | **Partial** | 驳回样本捕获唯一通路；无标注/评分/偏好收集 | 3B |
| 38 | Failure Mining | **Missing** | 失败信号散点存在，无聚合 | 3B |
| 39 | Hard Example Mining | **Missing** | — | 3B |
| 40 | Replay / Simulation | **Partial** | ReAct 回放 + commerce 两仿真器 + **SEO 仿真器已入库（F-14）**；90 天无人值守 sim 已跑有证据（F-25）；缺场景生成与在线态 | 3B |

### 3.1b 新增能力：数据中台（41–46，2026-08-17 按用户要求补充）

服务对象从「智能层」扩展为「业务域 + 商家 + agent 三方共用」；与 01–04 共用 Kafka/Lake/Doris 底座，不建第二套。

| # | 能力 | 状态 | 实测依据 | 三期批次 |
|---|---|---|---|---|
| 41 | 业务域数据接入与数仓分层（ODS/DWD/DWS/ADS） | **Missing** | orders/order_items/products/inventory/customers/funnel 全在 PG OLTP，无任何分层与同步 | 3A7 / 3I1 |
| 42 | 统一指标体系（Metric Registry，`ops_metrics` 兑现） | **Missing** | 二期 batch0-plan:386 明推迟至今；指标口径散在 12 个端点的 SQL 里，无注册表 | 3I0 |
| 43 | 统一取数服务（Data API） | **Missing** | 12 个统计端点各自 PG 直查 + Redis 缓存（含 `stats_trend` 旁路 RLS 先例 C-5） | 3I2 / 3I3 |
| 44 | 数据质量监控常态化 | **Partial** | 3A 将建 PG↔Doris 对账测试（一次性）；无常态 DQ 规则/质量分/告警 | 3I4 |
| 45 | 数据资产目录（表/指标/数据集元数据 + 血缘视图） | **Missing** | lineage_edges（3A6-1）与各 Registry 是元数据孤岛，无统一 catalog | 3I5 |
| 46 | 商家标准报表服务 | **Partial** | stats/overview 等即雏形，但口径不统一、性能靠缓存掩盖 | 3I6 |

### 3.2 Conflicting（相互冲突，必须在三期消解）

| # | 冲突 | 消解 |
|---|---|---|
| C-1 | **T-BIZ4 拓扑定案（单机 VPS、不上 K8s、删除 K8s）** vs Doris+数据面资源诉求必然命中其重估触发条件 | 3A 组 0 显式重估 T-BIZ4，出 ADR-Doris-Architecture（建议：交易面/数据面分离主机，见 §16 ADR-01） |
| C-2 | **两条事件总线**：ERP 领域事件 outbox→Redis（39 种类型）vs 平台 run 事件→Kafka Avro | 3A 统一：outbox 加 Kafka sink（`domain-events`），PG outbox 仍是唯一事实源 |
| C-3 | **新旧工具注册表并存（已收窄）**：seal 15/16、`UNBOUND_TOOLS`→1（F-16/21/26）；剩最后 1 个 handler 与旧表弃用切换 | 3C 收尾：绑最后 1 handler + 旧表转 Deprecated |
| C-4 | **`env` 隔离 PG 侧有、事件侧无**（Avro schema 无 env 字段） | 事件 schema v3（3A 组 0，不可追溯项 P1） |
| C-5 | `stats_trend` 等分析端点用 service 会话旁路 RLS 后手工过滤 | 分析迁 Doris 时逐查显式租户谓词 + 对照测试（3A/3H） |
| C-6 | `AgentDef.instructions` 就地覆盖 vs §27 Agent Version Registry 要求 | 版本表先行（3A 组 0，P4），存量视为 v1 起点 |

### 3.3 Deprecated（三期内计划弃用）

| 项 | 位置 | 弃用路径 |
|---|---|---|
| 旧工具注册表 | `agent/runtime/tools.py` | 3C 收编封口后弃用（双写并行 + 影子对比，沿二期迁移纪律） |
| `eval_cases` 旧写入路径（只写不读） | `services/shop_erp/api.py:887` | 3B EvalRegistry 建成后迁入并弃用 |
| `playbook_id="legacy:{agent_type}"` 占位 | `services/shop_erp/api.py:921-936` | 3A 结算器接真实 playbook 版本后清除 |
| `risk-metrics` 纯内存消费形态 | `risk_consumer.py` | 3A 加 Doris sink 后，内存攒批仅保留风控实时判定用途 |

### 3.4 Planned（已设计未实施 / 有依据的既定方向）

L-E 蒸馏（数据管道已按格式落，训练在 3E）；Bayesian/Evolutionary 搜索（接口 3C 留位、实现后置）；Debezium CDC（升级条件写入 ADR-03）；Kafka KRaft/RF/ACL（3H）；`ops_metrics` 指标层（二期明推迟，三期直接落 Doris、跳过 PG 物化视图中间态）。

---

# 第二部分 · 领域与数据

## 4. Ubiquitous Language（§52 第四步）

| 术语 | 定义（三期统一口径） |
|---|---|
| **Trajectory** | ≠ Trace。带 Identity/Context/Intent + 四版本（Agent/Model/Prompt/Workflow）+ Step[] + Result/Outcome/Cost/Latency/Safety/HumanAction/Evidence 的**学习资产**（输入文档 §10 结构全量采用）。不永久存储 Provider 私有 Chain-of-Thought；只存平台拥有的 structured decision / plan / tool decision / state transition / observation / critic result / evidence / summary |
| **Outcome** | 决策的延迟结算事实：Immediate/Delayed/Business/Human/User Feedback/System/Safety/Financial 八类（§11） |
| **Evaluation** | 多指标客观信号（多 Evaluator、多层），版本化（EvalVersion/EvaluatorVersion） |
| **Reward** | 优化算法使用的目标信号（≠ Evaluation），版本化、受 L-X 保护 |
| **Candidate** | 一切自改进产物的统一名词（prompt 变体/剧本新版/工具/路由策略/模型），统一走 Candidate→Eval→Gate→Experiment→Promotion |
| **Dataset** | 带 Lineage/Version/Split/Quality/Policy 的训练与评测数据资产；Sample 级治理字段（§34） |
| **Experiment** | Control/Variant/Cohort/Traffic Policy/Metric/Guardrail/Stop Condition/Result 的实验事实（§18） |
| **Gate** | 唯一门禁语义 = `Score.gate()`；一切晋级（eval、实验、模型上线、数据集准入）复用，不出现第二套 |
| **env** | sim/prod 第二隔离维，贯穿一切表、事件、指标、数据集、模型评估 |
| **Protected Core / L-X** | 自优化永远不可自动修改的区域（§32 全清单，见 §9.4） |

## 5. DDD Context Map（输入文档 §42 十二个 Bounded Context + §43 Authority 单一性）

| Context | 核心聚合 | Authority（§43：不允许 Authority Redundancy） | 落点 |
|---|---|---|---|
| Trajectory | AgentTrajectory · TrajectoryStep · EvidenceRecord | PG 元数据 + Raw Lake 全量（Lake = Immutable source） | `trajectory_archive.py` → `intelligence/trajectory/` |
| Outcome | AgentDecision · DecisionOutcome · OutcomeResolver | PG | 新结算器 + `engine/rsi/outcomes.py` |
| Evaluation | EvalSuite · EvalCase · EvalRun · Evaluator(Version) | PG（EvalRegistry） | `engine/eval/` → 持久化 + API |
| Reward | RewardSpec(Version) · RewardSample | PG | 新 `engine/reward/` |
| Dataset | Dataset(Version) · Sample · Split · Policy | **Dataset Registry = Dataset metadata authority** | 新 `intelligence/dataset/` |
| Analytics | dim/fact · MV | **Doris = Analytical source（仅此）** | 新 `analytics/`（DDL 入仓版本化） |
| Optimization | OptimizationJob · Objective · SearchSpace · Candidate | PG | `engine/rsi/` 扩展 |
| Experiment | Experiment · Variant · Assignment · Guardrail | **Experiment Service = Experiment authority** | 新 `intelligence/experiment/` |
| Training | TrainingJob · TrainingRun · Checkpoint | PG 元数据 + `map-models` 桶 artifact | 新 `intelligence/training/` |
| Model Registry | Model(Version) · Artifact · Capability · Benchmark · Cost · Provider · Deployment | **Model Registry = Model authority** | 新 `intelligence/models/` |
| Deployment | AgentVersion · Rollout(sim/shadow/canary/full) · Promotion | PG | `rsi/levels.py` 常量 → 状态机执行器 |
| Governance | ConsentPolicy · PrivacyClass · RetentionRule · LineageEdge | PG | 新 `intelligence/governance/` |
| **Metrics / Data Service**（v2.2 新增） | MetricSpec(Version) · DataView · DQRule · CatalogEntry | **Metric Registry = 指标口径 authority**（人与 agent 同源） | 新 `analytics/metrics/` + `analytics/service/` |
| **Agent Integration / Control Plane**（v2.3 新增） | Application · Capability · DataSource · Connector · AgentBinding · AccessPolicy | **Agent Control Plane = 接入与授权 authority** | 新 `agent/control_plane/` + Agent API/Console |

授权边界（§43 授权表全量采用）：**Postgres = Transaction Source of Truth；Raw Lake = Immutable/historical source；Doris = Analytical source；Dataset Registry = Dataset metadata authority；Model Registry = Model authority；Experiment Service = Experiment authority。** 能力冗余允许（Offline/Replay/Simulation/Online Eval 并存；Rule/LLM/Human/Business Judge 并存；Lake/PG/Doris 并存），Authority 冗余禁止。

工程约束：新表一律登记 `infra/db_bindings.TABLE_DB`（`tests/test_db_boundaries.py` 拦漏登）；含 tenant_id 自动受 RLS。3J 的控制面元数据最终进入 Agent-owned `agent_control` 逻辑库，ERP/Admin 只通过 Agent API 消费，不跨服务导入 ORM 或共享数据库凭据。

## 6. Data Architecture（输入文档 §7/§8，§52 第六步）

### 6.1 三级存储（§8）

| 层 | 载体 | 现状 → 三期 |
|---|---|---|
| **L1 Operational** | PostgreSQL（RLS，四逻辑库） | 已有。三期新增运营表全部入 PLATFORM 库；分析查询逐步撤出 OLTP（现 12 个统计端点全部 PG 直查 + Redis 缓存） |
| **L2 Raw / Historical** | MinIO/S3 | 单桶混装 → 分桶：`map-raw`（事件归档+轨迹，NDJSON+Parquet 双格式）、`map-datasets`、`map-models`；不可变前缀 + 生命周期策略 |
| **L3 Analytical** | **Apache Doris（新建）** | 职责严格限定（§7）：OLAP / Analytics / Feature Aggregation / Agent Metrics / Trajectory Query / Outcome Analysis / Evaluation Analysis / Experiment Analysis / Training Data Discovery。**不得承担**：Order Transaction / Payment Source of Truth / Inventory Transaction / Tenant Identity / Agent Runtime State Machine |

### 6.2 数据流（§8 拓扑，按实测修正接入方式）

```
PostgreSQL（OLTP）
    │
    ├── ERP outbox（已有）────→ Kafka `domain-events`(新 sink) ──┐   └→ Redis(SSE 保留)
    ├── run 事件（已有）──────→ Kafka `run-events`(不动) ────────┤
    └── CDC（预埋：3A 开 wal_level=logical；Debezium 按 ADR-03 条件后置）
                                                                ▼
                                              ┌── Raw Data Lake（MinIO 分层归档）
                                              └── Flink（扩展现有集群，不另建）
                                                        │
                                                        ▼
                                                      Doris
```

事件 Schema v3（**不可追溯项 P1**，BACKWARD 演进纪律沿用 Schema Registry）：`RUN_EVENT_V3`/`DOMAIN_EVENT_V1` 追加带默认值字段——`env`、`agent_version`、`playbook_version`、`prompt_version`、`workflow_version`、`tool_version`、step 级 `tokens_in/out`、`cost_usd`、`latency_ms`。payload 策略见 ADR-05：信封结构化 + payload JSON string 兜底 + Doris 解析视图。

### 6.3 在线 / 离线智能链路（§36/§37）

- **在线**：Agent Event → Kafka → Flink → Realtime Metrics → Routing/Risk/Optimization Signal。扩展现有 Flink（`risk_job.py` 不动）：新增 ①指标 sink Doris ②Outcome 结算窗口信号 job；checkpoint 迁 S3（`FLINK_CHECKPOINT_URI` 已支持）。
- **离线**：Raw Lake → Doris → Analysis → Dataset Factory → Training / Eval。

### 6.4 Feature / Signal Platform（§35）

统一 Signal Layer 覆盖 Agent/Business/User/Risk/Cost/Quality 六类信号；支持 offline feature / online feature / window aggregate / historical feature / experiment feature。**实现形态：Doris（离线+窗口）+ Redis（在线点查，沿用 `model_stats` EWMA 模式）双层，不建独立 Feature Store**——按 §35 要求以 **ADR-11** 记录否决理由与重估条件（出现训练/服务特征偏斜时重开）。

### 6.5 数据中台（v2.2 新增，能力 41–46 的架构）

```
业务域（orders/products/inventory/customers/funnel/analytics_events）
    │  批同步（3A2-3 管道复用）+ domain-events（3A1 流）
    ▼
ODS（Doris，按源表镜像）
    ▼
DWD 明细宽表（订单明细/漏斗明细/库存流水——含 env）
    ▼
DWS 聚合（SKU×日 · 租户×日 · 渠道×日——即二期欠的 ops_metrics）
    ▼
ADS 应用视图 ──┬── Data API（统一取数：强制租户+env 谓词，缓存统一）
              │      ├── X 应用统计端点（12 个全量迁入，PG 直查下线）
              │      ├── 商家标准报表（经营日报/漏斗/库存周转）
              │      └── 工作台（Eval/RSI/实验分析页同源取数）
              └── SignalSpec 供数（DomainPack Signals 契约从 DWS 取数）
```

三条硬规则：
1. **指标口径唯一**：每个指标在 Metric Registry 注册（定义/口径 SQL/负责人/版本）；Data API 与 SignalSpec 都按 Registry 出数——**agent 决策依据的信号和商家看的报表永远同口径**，否则「agent 说涨了、报表说跌了」会直接摧毁信任。实验平台（3D）的 Metric/GuardrailMetric 同样引用 Metric Registry。
2. **分层命名从 3A 第一张 DDL 就执行**（`ods_/dwd_/dws_/ads_` 前缀 + 智能层事实表并入同一命名空间，ADR-25）——分层约定是不可追溯项的近亲：命名错了，后补 = 全部重建。
3. **Data API 是唯一对外取数面**：X 应用/前端不得直连 Doris（服务层强制租户谓词，杜绝 C-5 旁路模式复发）。

### 6.6 Agent Integration / Control Plane（v2.3，批次 3J）

```
Agent Console（应用/数据源/连接器/绑定/策略/健康/审计）
                            │ Agent API（唯一接入面）
                            ▼
Agent Control Plane（Agent-owned agent_control 库）
   ├── Application Manifest / Capability Contract / Connector Contract
   ├── DataSource（HTTP/API · readonly Data API · Kafka/outbox · S3/MinIO · MCP）
   ├── AgentBinding（租户/环境/能力/数据源/操作范围）
   └── AccessPolicy + SecretRef + HealthCheck + AuditLineage
                            │
        ┌───────────────────┼───────────────────┐
        ▼                   ▼                   ▼
      MAPstore            MAPquant           MAPindustrial / 任意行业应用
```

五条硬规则：
1. **Agent 是接入 Authority**：ERP 负责电商交易，Admin 负责平台治理；二者不得复制 Application/Connector/Binding 的事实表，也不得直接访问 Agent 或商城数据库。
2. **契约先于适配器**：任意行业应用必须先提供 Manifest、Capability、Connector、版本与 env/tenant 语义；没有契约不得接入生产 Agent。
3. **不存裸凭据**：控制面只保存 `secret_ref`、允许的 schema/table/endpoint 范围与轮换元数据；密钥由 Secret Manager/部署环境提供，日志禁止回显。
4. **读写分离与最小权限**：默认只读 Data API；写操作需能力声明、租户策略与审批，禁止任意 SQL、任意内网回源和跨租户绑定。
5. **引擎与接入解耦**：3J 只管理“连什么、怎么连、能做什么、谁能做”，不把行业业务规则写入二期四引擎或 `agent/engine`；引擎仍按现有 DomainPack/Execution/Experiment/Eval 契约运行。

## 7. Doris Architecture（输入文档 §9，§52 第七步）

### 7.1 表模型全量设计（§9 要求的 12 维 + 14 事实，一张不少）

维度表（全部 Unique Key(id)，小表 broadcast，上游 = PG 批同步）：

| 维度表 | 说明 / 上游 |
|---|---|
| dim_tenant | 租户（PG tenants） |
| dim_user | 用户（PG users；分析侧仅 ID+分层属性，不落 PII 明细——治理 §15.1） |
| dim_agent | AgentDef 主档 |
| dim_agent_version | **P4 版本表**（3A 组 0 新建）同步 |
| dim_model | Model Registry 主档（3E 前先由 `MODEL_PROVIDERS_JSON` 导入占位） |
| dim_model_version | Model Registry 版本 |
| dim_prompt_version | PromptVariant 谱系（`text_path.py` 已有版本语义，补持久化） |
| dim_workflow_version | WorkflowDef 版本表（P4） |
| dim_tool | 统一工具注册表（name, version） |
| dim_skill | Skill 版本表（P4） |
| dim_application | X 应用 / domain pack 注册 |
| dim_experiment | Experiment Service（3D 起有真实上游，先建空表） |

事实表：

| 事实表 | Key 模型 | 分区 | 分桶 | 上游 | 落地波次 |
|---|---|---|---|---|---|
| fact_agent_runs | Unique(run_id) | 按日 Range + 动态分区 | hash(tenant_id) | run-events 聚合（run.completed/failed） | 3A |
| fact_trajectory_steps | Duplicate(tenant_id, run_id, seq) | 按日 | hash(tenant_id) | Lake routine load | 3A |
| fact_model_calls | Duplicate(tenant_id, run_id, seq) | 按日 | hash(tenant_id) | v3 事件 step 字段 | 3A |
| fact_tool_calls | Duplicate(tenant_id, run_id, seq) | 按日 | hash(tenant_id) | tool.call/result/blocked | 3A |
| fact_retrievals | Duplicate(tenant_id, run_id, seq) | 按日 | hash(tenant_id) | **3A 先在 runner 增发 `retrieval.*` 事件（现无信号源）** | 3A |
| fact_handoffs | Duplicate(tenant_id, run_id, seq) | 按日 | hash(tenant_id) | agent.handoff 事件 | 3A |
| fact_outcomes | Unique(decision_id, window) | 按月 | hash(tenant_id) | PG decision_outcomes 批同步 | 3A |
| fact_evaluations | Unique(eval_run_id, case_id) | 按月 | hash(tenant_id) | EvalRegistry（3B 起有上游） | 3B |
| fact_rewards | Unique(reward_id) | 按月 | hash(tenant_id) | Reward Platform | 3B |
| fact_feedback | Duplicate | 按月 | hash(tenant_id) | Human Feedback（驳回样本先行） | 3B |
| fact_experiments | Unique(experiment_id, variant, metric, window) | 按月 | hash(tenant_id) | Experiment Service | 3D |
| fact_cost | Aggregate(tenant_id, day, model, agent) SUM | 按日 | hash(tenant_id) | fact_model_calls 派生 | 3A |
| fact_failures | Duplicate(tenant_id, day) | 按日 | hash(tenant_id) | FAIL_EVENTS + critic.blocked + RiskIncident | 3A |
| fact_training_samples | Unique(sample_id) | 按月 | hash(tenant_id) | Dataset Factory | 3E |

### 7.2 十一维设计分析（§9 要求逐项，结论进 ADR-02）

| 维度 | 结论 |
|---|---|
| Duplicate Key | 事件/step 类高频追加事实（不可变、按序查询）一律 Duplicate，写入最快 |
| Unique Key | 有业务主键且可能回补/修正的事实（runs/outcomes/evaluations/samples）用 Unique（MoW 开启） |
| Aggregate Key | 仅 fact_cost 一类纯聚合事实；其余聚合用 MV 表达，避免 Aggregate 模型丢明细 |
| Partition | 全部按时间 Range 分区（日/月见上表）+ 动态分区自动建删 |
| Distribution | 统一 hash(tenant_id)——租户内查询本地化；超大租户倾斜时该表改 hash(tenant_id, run_id) |
| Materialized View | 首批三个：租户×日成本、租户×剧本×日命中率、模型×日调用/失败率 |
| Retention | 明细事实热 90 天；聚合/维度 2 年；到期分区自动删除（与 §15.3 治理联动） |
| Hot/Cold | Doris 冷热分层指向 MinIO（本地 SSD 热 → S3 冷），与 Lake 共用对象存储 |
| Compaction | 高频 Duplicate 表调 compaction 参数并入压测（3H）；routine load 攒批 ≥ 5s 减小版本数 |
| Tenant Query | 一切对外查询强制 tenant 谓词（服务层拼接，禁止透传原始 SQL）；C-5 教训写进测试 |
| Time Window Query | 分区裁剪 + 前缀索引（tenant_id, dt）覆盖主要窗口查询形态 |

---

# 第三部分 · 学习架构（§52 Learning Architecture）

## 8. Trajectory Platform（输入文档 §10）

Schema 采用输入文档 §10 全量结构：Identity / Context / Intent / 四版本（Agent/Model/Prompt/Workflow/Toolset）/ Step[]（ThoughtState·Plan·ModelCall·ToolCall·ToolResult·Retrieval·Observation·Handoff·Critique·Reflection·Replan）/ Result / Outcome / Cost / Latency / Safety / HumanAction / Evidence。CoT 禁令照抄（§4 术语表）。

**现状 → 交付**：
1. runner 接线 `EvidenceRecord` 落库（治「引擎-持久层断裂」，critic 三态进轨迹 step）；
2. `context_digest` 回填 signals 快照 ID / memory_ids / objective_id（**P2 不可追溯项**——存 ID 不存全文的既定设计补完）；
3. `tool_version` 接统一注册表（替换硬编码 `_LEGACY_TOOL_VERSION=1`）；
4. 新增 `retrieval.*`、`model.call`（step 级 token/cost/latency）事件；
5. Lake 侧 NDJSON→Parquet 双写；Doris `fact_trajectory_steps` 查询层；
6. Trajectory API（按 decision / agent_version / outcome_verdict / env 检索）。

## 9. Outcome / Reward / Self-Optimization 架构（§52 Self-Optimization Architecture）

### 9.1 Outcome Platform（§11）

八类 Outcome 全支持：Immediate / Delayed / Business / Human / User Feedback / System / Safety / Financial。三组件按 §11 全建：

- **Outcome Resolver**：per-domain 从 Signals 契约取观测值 → 写 `DecisionOutcome`（verdict: hit/miss/inconclusive/confounded）→ 回填 `AgentTrajectory.outcome_verdict` 与 `feeds_rsi`。
- **Delayed Outcome Scheduler**：scheduler 扫 `settle_at`（**P5**）；多窗口结算（7d/30d/90d 各一行）——客服 3 天复投诉、推荐最终购买、补货 14 天缺货率、SEO 30 天排名（§11 四例全部可表达，SEO 长窗口是二期契约已冻结的能力）。
- **Outcome Correlation**：holdout 基线（3D 前 `baseline_source=history`）；confounded 判定规则库（外生冲击标记）。

### 9.2 Evaluation Platform（§12）

12 种 Eval 全建制（落地深度标注）：Deterministic ✅ / Rule ✅（A 层已有）/ **LLM Judge** 新建 / **Pairwise Judge** 新建 / Human Eval 新建（标注通道）/ Business Eval（=Outcome 接入）/ Safety Eval（guardrail+critic 信号）/ Cost Eval ✅（软项已有）/ Latency Eval 新增 / Replay Eval ✅（B 层+回放）/ Simulation Eval ✅（C 层）/ Regression Eval（基线库新建）/ Adversarial Eval（扰动闸已有，场景生成 3E Synthetic 供给）。

11 个实体全部持久化（§12 清单照落）：EvalSuite / EvalVersion / EvalDataset / EvalCase / Evaluator / EvaluatorVersion / EvalRun / EvalResult / Evidence / Threshold / Gate。Gate 语义唯一：`Score.gate()`；Judge 打分只进软项、不碰三硬项（门禁语义不变）。**Eval-prod 背离监控**（F遗-3）：eval 分数与 prod 结算 verdict 相关性周报，背离超阈 → 告警 + 冻结该 suite 的 gate 资格——它是「发现 Eval 已经骗人」的唯一手段，列为 3C/3D 的准入条件。

### 9.3 Reward Platform（§13）

Evaluation 与 Reward 分离（§13 定义照抄）。八类全支持：Scalar / Multi-objective / Process / Outcome / Human Preference / Business / Safety Penalty / Cost Penalty。参考公式（§13）作为首个 RewardSpec 模板：

```
reward = correctness*0.35 + business_value*0.25 + user_satisfaction*0.20 + safety*0.20
         − normalized_cost_penalty − latency_penalty
```

RewardSpec **版本化并进 L-X 受保护资源**（改 reward 定义 = 改优化目标，必须人审）；Process Reward 契约三期定稿、训练消费在 3F。

### 9.4 Optimization Platform（§16/§17）与自优化闭环（§30/§31/§32）

**12 个 Optimizer 全部登记在统一接口下**（§16 清单照落）：Prompt / Few-shot / Workflow / Tool / Model Router / Memory / RAG / Context / Planning / Agent Policy / Cost / Latency。统一接口（§16）：`OptimizationJob → OptimizationObjective → Search Space → Candidate[] → Evaluation → Ranking`。

**算法（§17）**：Grid Search、Random Search 完整实现；Bandit（从 model_router ε-greedy 推广到剧本阈值——二期 L-A 的既定方向）；LLM-generated Candidate（L-B/L-C 通路）；Gradient-free Prompt Search、Preference-based Optimization 窄通路；Bayesian / Evolutionary / Population-based 接口留位实现后置（Planned）；RL / Multi-Agent Optimization / Meta-learning 为未来扩展（§17 原文）。

**Self-Optimization Loop（§30 全序列照建）**：Observe→Collect→Evaluate→Diagnose→Generate Candidate→Offline Eval→Replay→Simulation→Safety Gate→Shadow→Canary→A/B→Promotion→↺，路径不得跳级（二期红线继承）。

**自治级别（§31）：架构支持 L0–L5 全级**，生产启用由 Policy 决定——三期 Policy 默认：L0–L3 可用，L4 仅 sim+白名单租户实验，L5 完成 Policy 表达与拦截测试后保持关闭。

**Protected Core（§32 全清单并入 L-X，只增不减）**：Authentication / Authorization / Tenant Isolation / RLS / Secret Handling / Billing Ledger / Payment Integrity / Audit Integrity / Eval Gate / Promotion Policy / Safety Boundary / Root Policy / Training Data Access Policy —— 在 `rsi/guard.py` 现有 8 项（Guardrails/审批/预算/风控 DSL/Gate 阈值/LEVEL_TABLE/Pacing/Guard Metrics）基础上扩齐，每项有拦截测试。

## 10. Experiment Platform（输入文档 §18）

实验对象结构照落：Experiment{Control, Variant, Cohort, Traffic Policy, Metric, Guardrail Metric, Stop Condition, Result}。八种模式全支持：Offline / Replay / Simulation ✅（eval 三层即离线三态）+ Shadow / Canary / A-B / Multi-Armed Bandit / Progressive Rollout（新建执行器，`ROLLOUT_STAGES` 常量→状态机）。

关键设计：分流单元默认 tenant×playbook，**域可声明单元类型**（SEO 页面互链污染 holdout 的问题按域配置解决——二期双域校验发现的洞）；**永久 holdout**（自优化永不可触碰对照组，周期长于一切 observation_window，Goodhart 防护）；Guardrail 劣化自动停（复用 guard_metrics 判定）；实验结论只认 prod 样本用于放权（二期红线继承）。

## 11. Training Architecture（输入文档 §19–§24，§52 Training Architecture）

### 11.1 Training Platform（§19，正式包含、不是 Optional）

最低能力八实体全建：TrainingJob / TrainingConfig / TrainingDataset / Checkpoint / Trainer / TrainingMetric / Artifact / ModelVersion。七种训练类型全部有归宿：SFT、Preference Optimization、Distillation、Reward Model Training、RL/Agent Policy Training（3F）、Tool-use Training、Planning Training（数据集类型先行，训练随窄通路扩展）。

**Trainer 实现为 Adapter 层**（与 §21「具体算法通过 Adapter 支持、不锁死实现」同一原则）：`api` 态（provider 微调 API）与 `local` 态（租用 GPU + LoRA 脚本，代码入仓、执行在外）。GPU 调度与 checkpoint 存储各出 ADR（§16 清单）。

### 11.2 SFT（§20）

重点数据：high quality answer / correct tool call / correct plan / correct routing / successful trajectory / human corrected result。可复现字段全记录：base_model / dataset_version / training_config / seed / checkpoint / metrics / code_version。

### 11.3 Preference Learning（§21）

chosen/rejected 六来源全接：Human Preference（标注通道）/ Business Outcome（hit vs miss 结算对）/ Eval Ranking / A-B Result / Successful vs Failed Trajectory / Expert Correction（**驳回样本 N3 是已在生产的最高质量负样本源**）。算法经 Adapter，不锁死实现。

### 11.4 Distillation（§22）——训练环首条窄通路

Strong Model → Generate/Label → High Quality Dataset → Smaller MAP Model。八场景全部登记为候选（Intent Classification / Tool Routing / Query Rewrite / RAG Ranking / Customer Support / Structured Extraction / Planning / Critic），**首条通路从 Intent Classification 或 Tool Routing 二选一起步**（标注成本最低、Eval 判定客观），端到端打穿：标注→Distillation Dataset→训练→Model Eval→Registry→Gateway 挂载→shadow。蒸馏的正确期待是**能力下沉与单位经济改善**（二期 §2.4 L-E 定调），验收指标即成本降幅。

### 11.5 Reward Model（§23）

Pipeline 全建：Preference Data → Reward Dataset → RM Training → Reward Evaluation → RM Registry。Reward Model 必须版本化（进 Model Registry，模型类别 = Reward Model）。

### 11.6 RL / Policy Learning（§24，批次 3F）

完整基础设施 + **一条可运行的受限路径**：目标限定 Tool Selection / Model Selection / Routing / Planning / Workflow Decision（§24 清单），不训通用 Foundation Model。路径：bandit → contextual bandit → 离线 RL 渐进，全程过 gate 进 shadow。

## 12. Model Registry / Lineage / 版本化（输入文档 §25–§28、§41）

### 12.1 Model Registry（§25）

八实体全建：Model / ModelVersion / ModelArtifact / ModelCapability / ModelBenchmark / ModelCost / ModelProvider / ModelDeployment。八类模型全管：External / Open-weight / Fine-tuned / Distilled / Reward / Embedding / Rerank / Judge。**现网外部模型第一批入册**（`MODEL_PROVIDERS_JSON` 迁为 Registry 数据，model_router 从 Registry 解析）；新模型（含外部升版）先过基准 EvalSuite 才进 routing 白名单；serving 统一经 model_router/new-api，自托管模型挂 OpenAI 兼容端点——复用熔断/成本选路/failover。

### 12.2 Model Lineage（§26）与 Full Lineage（§28）

双向可查链照建：Production Output ↔ Model Version ↔ Training Run ↔ Dataset Version ↔ Samples ↔ Original Trajectory。实现：通用 `lineage_edges` 表（src_type/src_id/dst_type/dst_id/edge_type/created_at），各平台创建对象时落边。Full Lineage 全环（§28）：User→Run→Trajectory→Outcome→Evaluation→Dataset→Training→Model→Agent Candidate→Experiment→Deployment→Run↺，任一步可追前因后果——即 §14 Observability 五连问的数据基础。

### 12.3 Agent Version Registry（§27）与版本化/回滚（§41）

AgentVersion 十要素照落：Prompt / Workflow / Model Policy / Toolset / Skillset / Memory Policy / RAG Policy / Guardrails / Eval Result / Deployment State。**§41 九类对象全部版本化**：Prompt ✅（谱系已有，补持久化）/ Workflow（P4）/ Agent（P4）/ Model（Registry）/ Dataset（Registry）/ Reward Model（Registry）/ Eval（EvalVersion）/ Optimizer（Job 配置版本）/ Policy（Governance）。六操作全支持：rollback / pin / freeze / disable / replay / reproduce。

## 13. Failure Intelligence / Drift / Continuous（输入文档 §29/§39/§40）

- **Failure（§29）**：Taxonomy 六实体（Failure Taxonomy / Cluster / Root Cause / Signature / Regression Signature / Hard Example）+ 13 类自动发现全部入枚举契约：Prompt / Tool / Model / RAG / Memory / Planning / Workflow / Timeout / Cost Explosion / Loop / Hallucination / Policy / Business Failure。聚类窄通路：signature（error 归一化 + 版本四元组）分组 + LLM 辅助归类；Hard Example 自动入 Regression Dataset。
- **Drift（§39）**：九类全建检测器（Input / Task / Outcome / Reward / Model / Tool / Retrieval / Cost / Latency Drift），PSI/KS 于 Doris 日窗口计算；响应链 Detect→Alert→Eval→Candidate/Retrain 照落。
- **Continuous Training（§40）**：Data Window→Dataset Build→Quality Gate→Training→Model Eval→Shadow→Canary→Production 全管线；五种触发全支持：manual / scheduled / threshold-triggered / drift-triggered / performance-triggered（3G 启用，前四批只建触发器契约）。

## 14. Observability（输入文档 §38）

七类可观测全覆盖：Data Pipeline / Dataset / Eval / Optimizer / Training / Model / Experiment Observability。验收标准 = 五连问一键可答（lineage 反向遍历视图）：**为什么这个 Agent Version 上线？用了哪个 Dataset？哪个 Eval 通过？哪个 Experiment 证明它更好？当前为什么回滚？** 现有 OTEL tracing 保留；管道心跳（pipeline_health）扩展到新消费者。

## 15. Data Governance（输入文档 §33/§34）

### 15.1 十二项全覆盖（§33）

PII Classification / Sensitive Data / Tenant Ownership / Retention / Deletion / Right to Forget / Training Consent / Data Masking / Data Export / Data Lineage / Dataset Approval / Cross-tenant prohibition。核心裁决照抄输入文档：**「某租户的 Agent 数据是否允许训练共享模型必须是明确 Policy，而不是默认行为」**——`TenantPolicy.training_consent ∈ {none, own_models, shared_models}`，默认 `none`；consent 过滤是 Dataset 构建期硬闸（违规 = 构建失败，有拦截测试）。

### 15.2 训练样本治理字段（§34 十二字段全量，**P3 不可追溯项**）

`sample_id / tenant_id / source / consent_scope / trajectory_id / dataset_id / privacy_class / redaction_version / label_source / quality_score / created_at / retention`——Sample 表从第一天含全字段。

### 15.3 Synthetic 标记（§15）

Scenario / Task / Adversarial / Failure Generator + User/Environment Simulator + Synthetic Trajectory/Preference 全部纳入 Dataset Factory；合成数据强制六字段标记：`source=synthetic / generator_model / generator_version / generation_prompt / generation_time / quality_score`，**不得与真实数据无标记混用**（构建期断言）。

---

# 第四部分 · 工程与实施

## 16. Architecture Decision Records（输入文档 §49 全部 22 项 + 补充 2 项）

产出到 `docs/phase3/adr/`，编号与归属批次：

| # | ADR（§49 原名） | 批次 | 预置建议（定稿以 ADR 为准） |
|---|---|---|---|
| 01 | ADR Doris Architecture | 3A | 交易面/数据面分离主机；显式重估并修订 T-BIZ4 适用范围 |
| 02 | ADR Doris Table Model | 3A | §7.1/§7.2 设计定稿 |
| 03 | ADR CDC | 3A | outbox→Kafka + 批同步为主；`wal_level=logical` 预埋；Debezium 升级条件明示 |
| 04 | ADR Raw Lake | 3A | 三桶分层 + NDJSON/Parquet 双格式 + 沿用轨迹分区 layout |
| 05 | ADR Trajectory Schema | 3A | §8 交付 + payload 信封结构化策略 |
| 06 | ADR Outcome Model | 3A | 多窗口结算 + confounded 规则库 |
| 07 | ADR Dataset Storage | 3E | Parquet + PG manifest；不上 Iceberg/Hudi（理由与重估条件记录） |
| 08 | ADR Dataset Versioning | 3E | manifest diff + 冻结版不可变 |
| 09 | ADR Evaluation Runtime | 3B | EvalRegistry PG 持久化 + Judge 经 model_router |
| 10 | ADR Reward Architecture | 3B | RewardSpec 版本化入 L-X |
| 11 | ADR Feature Store | 3A | **否决独立 Feature Store**（§35 允许的 ADR 论证路径）+ 重估条件 |
| 12 | ADR Optimization Search | 3C | OptimizationJob 统一接口 + 算法分级落地 |
| 13 | ADR Experiment Assignment | 3D | tenant×playbook 默认单元 + 域声明单元类型 + 永久 holdout |
| 14 | ADR Training Runtime | 3E | Trainer Adapter 双态 |
| 15 | ADR GPU Scheduling | 3E | 租用/按需，不自建集群；排队与配额模型 |
| 16 | ADR Checkpoint Storage | 3E | `map-models` 桶 + 保留策略 |
| 17 | ADR Model Registry | 3E | 外部模型入册 + router 从 Registry 解析 |
| 18 | ADR Model Serving | 3E | 统一经 model_router/new-api，OpenAI 兼容端点 |
| 19 | ADR Continuous Training | 3G | 五触发器 + 速率绑定环境反馈（二期限速原则延伸） |
| 20 | ADR Tenant Training Policy | 3A | consent 三态默认 none |
| 21 | ADR Data Retention | 3A | 分层保留（明细 90d / 聚合 2y / Lake 不可变长存）+ 删除级联 |
| 22 | ADR Lineage | 3A | 通用边表 + 各平台写入约定 |
| 23 | ADR Event Schema v3（补充） | 3A | env + 版本四元组 + step 成本；BACKWARD 纪律 |
| 24 | ADR Event Bus Unification（补充） | 3A | outbox 加 Kafka sink；Redis 保留 SSE；Authority 不变 |
| 25 | ADR 数仓分层与指标口径（v2.2 新增） | 3A/3I | `ods_/dwd_/dws_/ads_` 命名 + Metric Registry 为口径唯一 Authority，SignalSpec/Data API/实验指标同源 |
| 26 | ADR Data API（v2.2 新增） | 3I | 唯一取数面；强制租户+env 谓词；缓存与限流统一；X 应用不得直连 Doris |
| 27 | ADR Agent Integration & Control Plane（v2.3 新增） | 3J | Agent-owned 接入 Authority；Manifest/Capability/Connector 契约；secret_ref；租户/env/操作范围与审计；ERP/Admin 不复制控制面事实 |

## 17. TDD Matrix（输入文档 §44：RED→GREEN→REFACTOR，每个 Task 强制）

通用 12 类 + Agent Intelligence 特有 6 类，映射到模块与批次：

| 测试类型 | 覆盖对象（示例） | 批次 |
|---|---|---|
| Domain Unit Test | Resolver 判定、RewardSpec 计算、分流哈希、lineage 遍历 | 全程 |
| Application Test | 结算调度、Eval API、实验生命周期、训练任务编排 | 全程 |
| Contract Test | 事件 v3 序列化、OptimizationJob 接口、Trainer Adapter、Environment 协议 | 全程 |
| Integration Test | Kafka→Flink→Doris 端到端、Lake routine load、Registry→router 解析 | 3A/3E |
| Data Quality Test | Doris 对账（PG vs Doris 行数/金额）、轨迹完整率、样本字段完备率 | 3A 起 |
| Migration Test | 版本表迁移、eval_cases 迁入、Registry 导入 | 各批次 |
| Replay Test | 轨迹回放一致性、实验可回放、rollout 状态机重放 | 3B/3D |
| Idempotency Test | 消费者重复消费、结算重入、routine load 重复导入 | 3A |
| Tenant Isolation Test | Doris 查询强制租户谓词、Lake 前缀隔离、跨租户样本拦截 | 3A/3E/3H |
| Failure Injection Test | 消费者宕机/Doris 不可用/训练中断恢复 | 3H |
| Regression Test | 回归基线库自动比对 | 3B 起 |
| Performance Test | Doris 查询 SLA、routine load 吞吐、结算批量 | 3H |
| **Eval Regression Test** | suite 版本升级不降分；gate 阈值变更走 L-X 审批 | 3B |
| **Dataset Leakage Test** | train/eval split 无交集；held-out 对 RSI 不可见；sim/prod 不混 | 3E |
| **Training Reproducibility Test** | 同 seed+dataset_version 重跑指标差 < 阈值 | 3E |
| **Model Regression Test** | 新 ModelVersion 过基准集才可路由 | 3E |
| **Experiment Assignment Test** | 分流确定性/均衡性/holdout 永不触碰 | 3D |
| **Reward Consistency Test** | RewardVersion 固定时同输入同输出；改版走人审 | 3B |
| **Agent Integration Contract Test** | Manifest/Capability/Connector/Binding 版本兼容、幂等、未知字段 fail-loud | 3J |
| **Connector Security Test** | secret_ref 不落值；allowlist、tenant/env/scope、撤销与审批写操作 fail-closed | 3J/3H |

## 18. Dependency Graph（§52 第十三步）

```
3A 数据地基 ──┬──→ 3I 数据中台（与 3B 并行；3I0 指标注册表先于 3D）
              ├──→ 3B 评测智能 ──┬──→ 3C 优化平台 ──→ 3D 实验平台 ──┐
（事件v3/Doris/│   （EvalRegistry/ │  （OptimizationJob│（分流/holdout/  │
  结算器/版本表/│    Reward/背离/  │    L-C·L-D/       │  canary/drift） ├─→ 3G 持续智能 ─→ 3H 硬化
  Lake/血缘）  │    失败挖掘）    │    注册表封口）    │                │
              └──→ 3E 数据集与训练（3B 后可并行）──→ 3F 策略学习 ──────┘
                   （Dataset/Registry/蒸馏窄通路）    （RM/RL 受限路径）
3I 数据中台 ──┐
3D 实验平台 ──┼──→ 3J Agent Integration / Control Plane ──→ 3G 持续智能 ──→ 3H 硬化
3B 契约/评测 ─┘
关键跨批依赖：
  Metric Registry(3I0) 是 3D 实验 Metric/Guardrail 的口径源、SignalSpec 换源(3I1)的前置
  背离监控(3B) 是 3C L-C 以上 optimizer 与 3D prod 实验的准入条件
  结算器(3A) 是 3B Business Eval、3C RSI 真数据、3E Preference 数据的共同前置
  版本表(3A) 是 3D 回滚执行器与全部 lineage 的前置
  Experiment Service(3D) 是 3G 自动实验的前置
  3I/3D/3B 是 3J 的控制面契约前置：3J 只编排应用、能力、数据源、连接器与授权，不复制业务/实验 Authority
  3J 是 3G 多应用自动化与 3H 接入安全终验的前置；3J 不反向改变二期四引擎语义
```

## 19. Detailed Phase 3 Plan（输入文档 §45 批次 + §46 粒度 + §47 任务规格）

任务编号 `<批次><组>-<子>`（沿二期惯例）；组 0 = 前置/不可追溯项。**并行开发的泳道边界、热点文件协议、迁移号预分配与跨线握手契约见 `docs/phase3/parallel-plan.md`**（多线开工前必读；边界以该文为准）。**每批次开工前产出 `docs/phase3/batch3X-plan.md`**，将本节任务全部展开为 §47 全字段规格（模板见 §19.9），并沿二期批次计划模板（现状实测/任务表/关键约定/出口验收/风险/边界）。工期按二期节奏估算、含 1.5× 缓冲心理预期；串行合计约 71 周（3C 收口缩至 7 周；v2.2 新增 3I 6 周；v2.3 新增 3J 6 周），**3I 与 3B 并行、3E 与 3C/3D 并行、3J 与 3G 前半并行、3F 与 3G 部分并行时约 51–56 周**（3J 依赖 3I/3D/3B 契约冻结，不得抢跑）。

### 不可追溯五项（P1–P5，全部在 3A 组 0，性质同二期 N1–N4：只是「开始记录」，推迟一天少一天数据）

| # | 项 | 成本 | 推迟的代价 |
|---|---|---|---|
| P1 | 事件 schema v3（env+版本四元组+step 成本进 Avro） | 3d | 事件侧 env/成本归属历史不可补采 |
| P2 | Trajectory context_digest 回填 | 2d | 轨迹永远缺上下文，蒸馏数据集缺条件字段 |
| P3 | Sample 治理字段 + TenantPolicy.training_consent（默认 none） | 2d | 无 consent 的历史数据合规上只能弃用 |
| P4 | AgentDef/WorkflowDef/Skill 版本表 + Playbook 持久化 | 3d | instructions 每覆盖一次丢一个版本，血缘起点缺失 |
| P5 | Outcome 结算器上线 | 5d | 每天新增「已决策、无结算」过期样本 |

### 19.1 批次 3A · Data Foundation（10 周）

范围 = §45 3A 清单全项：Trajectory / Outcome / Event Schema / Raw Lake / Doris / CDC / Lineage / Data Governance。

| 组 | 任务 | 内容 |
|---|---|---|
| 3A0 前置（二期承接 + 不可追溯） | 3A0-1 | T-BIZ4 重估定案 + 数据面资源就位（ADR-01；**外部关键路径，第一周启动**） |
| | 3A0-2 | 「0 行引擎改动」grep 判据 + 引擎六不变量进 CI（F遗-9；SEO pack 本体已入库 F-14，只补断言） |
| | 3A0-3 | P1 事件 schema v3（ADR-23） |
| | 3A0-4 | P4 版本表迁移（AgentDef/WorkflowDef/Skill/Playbook） |
| | 3A0-5 | P5 结算器窄通路（commerce 域 resolver + settle 调度；F遗-2） |
| | 3A0-6 | P2 context_digest 回填 + P3 治理字段/consent 落表（ADR-20） |
| | 3A0-7 | 补 `batchF-plan.md` 收口文档（F-1..F-30 事实回填；旗标灰度已由结项前完成，不再是任务） |
| | 3A0-8 | **guard_metrics 定时消费器（转-6）**：scheduler 周期评估守护指标 → 劣化调 F-24 回滚执行器；prod 旗标已开，此项与 3A0-1 并列第一优先 |
| 3A1 事件总线合一 | 3A1-1..3 | outbox 加 Kafka `domain-events` sink（ADR-24）· Avro 化信封 · 影子消费对比两周 |
| 3A2 Doris | 3A2-1..5 | 部署（compose，ADR-01 形态）· 12 维 + 3A 波次 10 事实表 DDL 入仓 · routine load/批同步管道 · 首批 3 个 MV · 对账测试（Data Quality） |
| 3A3 Raw Lake | 3A3-1..3 | 三桶分层 + 生命周期（ADR-04）· 轨迹 Parquet 双写 · 事件归档 job |
| 3A4 Flink 扩展 | 3A4-1..2 | 指标 sink Doris（治「24h 即焚」）· checkpoint 迁 S3 |
| 3A5 信号补齐 | 3A5-1..2 | runner 增发 retrieval.* / model.call step 事件 · tool_version 接统一注册表 |
| 3A6 Lineage/治理 | 3A6-1..3 | lineage_edges 表 + 首批写入方（ADR-22）· retention 策略与删除级联（ADR-21）· 分析端点第一批迁 Doris（含租户谓词对照测试，治 C-5） |
| 3A7 业务域接入（v2.2 新增） | 3A7-1..2 | 业务域 ODS 批同步（orders/order_items/products/inventory/customers/funnel）· 数仓分层命名约定定稿（ADR-25）+ DWD 首表（订单明细宽表） |

**出口追加（v2.2）**：业务域 ODS 六表在 Doris 可查且对账通过；全部 DDL 遵循 `ods_/dwd_/dws_/ads_` 命名。

### 19.1b 批次 3I · 数据中台（v2.2 新增，6 周，3A 后与 3B 并行）

范围 = 能力 41–46。**3I0 指标注册表必须先于 3D 开工**（实验 Metric 引用它）。

| 组 | 内容 |
|---|---|
| 3I0 | **Metric Registry**（指标定义/口径 SQL/负责人/版本；`ops_metrics` 兑现；ADR-25）——SignalSpec/Data API/实验指标三方同源的口径 Authority |
| 3I1 | 数仓分层建设：DWD 宽表（订单/漏斗/库存流水）· DWS 聚合（SKU×日/租户×日/渠道×日）· ADS 视图 · SignalSpec 供数切换到 DWS（agent 与报表同口径的落地点） |
| 3I2 | **Data API 统一取数服务**（强制租户+env 谓词、按 Registry 口径出数、缓存与限流统一；ADR-26） |
| 3I3 | 分析端点全量迁移：剩余 9 个统计端点迁 Data API（3A6-3 已迁 3 个示范），PG 直查下线，新旧对照测试逐端点 |
| 3I4 | 数据质量常态化：DQ 规则引擎（及时性/完整性/一致性/唯一性）+ 质量分 + 告警（3A 对账测试升级为常态） |
| 3I5 | 数据资产目录：表/指标/数据集统一 catalog（聚合 lineage_edges 与各 Registry 元数据 + 质量分）+ 工作台 DataCatalogPage |
| 3I6 | 商家标准报表：经营日报/转化漏斗/库存周转（X 应用消费 Data API；**不做自助拖拽 BI**） |

**出口**：指标口径唯一验证（同一指标 Data API 与 SignalSpec 出数一致，测试断言）；12 个统计端点全部走 Data API 且 PG 直查 grep → 0；DQ 告警演练；商家日报可出。

**出口验收**：§50 第一环前四步（executes→trajectory captured→outcome correlated→Doris/Lake available）全通；`feeds_rsi=True` 真实样本 > 0；事件进 Doris 端到端 ≤ 5 min；PG↔Doris 对账通过；0 行引擎改动判据 CI 绿。

### 19.1c 批次 3J · Agent Integration & Control Plane（v2.3 新增，6 周，3I 后开工）

范围 = **Agent 独立管理端 + 跨行业应用接入控制面**。本批次不是再造一个 ERP/Admin，也不是把业务规则塞进 Agent 引擎；它把“Agent 接入哪些应用、读哪些数据、用什么连接方式、允许哪些动作”做成 Agent 服务自己的 Authority。上游：3A 事件/env/版本契约、3B 评测与治理契约、3D 实验/晋级契约、3I Metric/Data API 契约。目标行业首批为 MAPstore，随后用同一契约接入 MAPquant、MAPindustrial 和任意外部应用。

| 组 | 内容 |
|---|---|
| 3J0 | **契约与 Authority 冻结**：Application Manifest、Capability Contract、Connector Contract、版本/环境/租户语义；定义 `Application`、`Capability`、`DataSource`、`Connector`、`AgentBinding`、`AccessPolicy` 聚合；Agent Control Plane 为唯一接入 Authority；控制面迁移号、`agent_control` 逻辑库与 db binding 登记（ADR-27） |
| 3J1 | **Application Registry**：注册 MAPstore/量化/工业/自定义应用，声明能力清单、版本、环境、租户映射、健康状态和兼容范围；支持 Manifest 校验、版本升级、停用与回滚 |
| 3J2 | **Data Source Registry**：HTTP/API、只读 Data API、Kafka/outbox、S3/MinIO、MCP 等连接类型；保存 schema/endpoint/table allowlist、数据分类、刷新/延迟语义和 `secret_ref`，禁止保存裸密码/Token |
| 3J3 | **Connector & Binding**：连接器测试、重试/超时/幂等/断路器；将 Agent 能力绑定到应用与数据源，按 tenant + env + capability + operation scope 授权；默认只读，写操作必须声明能力并走审批 |
| 3J4 | **Policy / Security / Governance**：平台管理员与租户管理员分权；跨租户/跨环境绑定拦截；禁止任意 SQL、任意内网回源和越权 endpoint；secret 轮换、撤销、最小权限、审计与 lineage；sim 结果不得触发 prod 放权 |
| 3J5 | **Health / Observability**：连接测试与定时探活，记录延迟、错误率、超时、断路、最近成功时间、数据新鲜度、死信；所有配置变更、授权、撤销和连接测试写审计 |
| 3J6 | **Agent Console 管理端**：独立 Agent Console（建议 `webfront/apps/agent-console`，可部署为 `agent.metaflowing.com`）；页面 `/agent/apps`、`/agent/data-sources`、`/agent/connectors`、`/agent/bindings`、`/agent/policies`、`/agent/health`、`/agent/audit`。Admin `/config` 与 ERP `/agent` 只保留入口/只读摘要，不再持有接入事实 |
| 3J7 | **MAPstore 适配与行业扩展样例**：以 MAPstore 为首个真实接入，绑定商品/订单/库存等能力到 Data API；用 mock MAPquant/MAPindustrial 验证新增行业只需 Manifest + Connector Pack，不修改 `agent/engine`、`agent/execution`、实验与评测核心 |
| 3J8 | **验收与迁移收口**：契约/安全/租户隔离/连接健康/审计/撤销/回滚测试；旧 Admin/ERP 入口迁移；控制面独立数据库边界、API 文档、部署 runbook 和 ADR-27 定稿 |

**三期顺序约束**：`3I（数据与指标契约） → 3J（Agent 接入控制面） → 3G（多应用持续智能） → 3H（安全/规模终验）`。3J 可以与 3G 前半并行实现，但必须在 3I Data API、3B 评测/治理和 3D 实验接口冻结后开始，不得让各 X 应用自行发明连接/授权语义。

**TASK 3J0-1 §47 要点**：Domain Rules——Manifest/Capability/Connector 必须版本化且未知字段 fail-loud；`secret_ref` 只指向外部 Secret Manager；任何 binding 必须带 tenant、env、capability、operation scope；跨服务只走 Agent API。Tests First：MAPstore manifest 可注册并幂等；重复 binding 不产生重复事实；sim/prod、租户、能力 scope 交叉访问均被拦截；ERP/Admin 代码无 Agent 控制面 ORM 导入。

**TASK 3J3-1 §47 要点**：连接失败必须可重试、可观测、可撤销，不能静默降级到直连数据库；写操作缺少审批或能力声明时 fail-closed；连接器不得把第三方响应中的凭据写入日志或轨迹。

**TASK 3J6-1 §47 要点**：Console 只调用 Agent API，不直接连 `agent_control` 数据库；前端显示数据源类型、权限范围、健康与审计，不显示 secret 值；管理员撤销 binding 后，下一次调用必须即时拒绝并留下审计证据。

## 3J 排期与依赖

```
周1    3J0 契约/Authority/ADR-27/迁移号冻结
周2    3J1 Application Registry · 3J2 Data Source Registry
周3    3J3 Connector & Binding
周4    3J4 Policy/Security · 3J5 Health/Audit
周5    3J6 Agent Console · 3J7 MAPstore + mock 行业样例
周6    3J8 集成、迁移、边界测试与验收
```

**3J 出口验收（全绿才进入 3G 多应用自动化与 3H 接入安全终验）**：

| # | 验收项 | 怎么验 |
|---|---|---|
| 1 | Agent 接入 Authority 唯一 | 架构测试断言 ERP/Admin/X 应用无控制面 ORM/数据库凭据；所有注册/绑定走 Agent API |
| 2 | MAPstore 可接入 | Console 注册 Manifest → 配置 DataSource → 测试 Connector → 创建 Binding → Agent 读取允许能力；全程审计 |
| 3 | 任意行业扩展不改引擎 | mock MAPquant/MAPindustrial 仅新增 Manifest + Connector Pack；二期四引擎、3B–3I 回归全绿 |
| 4 | 安全边界 | 裸凭据扫描为 0；任意 SQL/越权 endpoint/跨租户/跨 env/无审批写操作全部 fail-closed |
| 5 | 撤销与回滚 | binding/secret 撤销在下一次调用生效；连接器版本可回滚；配置变更有操作者/时间/原因/前后值摘要 |
| 6 | 健康与可观测 | 探活、P95、错误率、断路、数据新鲜度、死信可查询并可告警；失败不影响交易面 |
| 7 | 独立数据库边界 | Agent control 表全部登记 `agent_control` binding；迁移、RLS、备份恢复与删除级联演练通过 |
| 8 | ADR-27 定稿 | 状态=已定案，Agent Console/API/OpenAPI/runbook 与契约版本一致 |

## 3J 风险与边界

| 风险 | 缓解 |
|---|---|
| 🔴 控制面变成新的业务网关 | 只做注册、连接、授权、健康、审计；订单/支付/库存/量化策略仍由各应用 Authority 负责 |
| 🔴 凭据泄漏或任意回源 | `secret_ref` + allowlist + Secret Manager；日志/轨迹脱敏；默认只读；无任意 URL/SQL |
| 🟠 Admin/ERP 再复制一套接入配置 | 3J0 架构测试禁止重复事实；旧入口降级为 Agent Console 链接/摘要 |
| 🟠 行业差异污染 Agent 引擎 | Capability/Connector Pack 隔离行业差异；`agent/engine` 与 `agent/execution` 只消费稳定契约 |
| 🟡 控制面故障影响运行时 | 运行时缓存已批准 binding；控制面不可用时禁止新增/变更授权，但不阻断已授权且未过期的只读调用；策略按安全边界降级 |

## 3J 明确不做

不做通用 Agent 市场/插件市场；不做 ERP、量化或工业业务逻辑；不允许 X 应用直连 Agent control DB；不把第三方数据库账号复制到商城或 Admin；不因 3J 重写二期四引擎、3B–3I 已冻结的核心契约。

### 19.2 批次 3B · Evaluation Intelligence（8 周）

范围 = §45 3B 全项：Eval Platform / Reward / Failure Mining / Replay / Simulator / Benchmark / Human Feedback。

| 组 | 内容 |
|---|---|
| 3B0 | EvalRegistry 11 实体持久化 + `eval_cases` 迁入 + Eval API + EvalPage 前端（F遗-10 前半） |
| 3B1 | LLM Judge + Pairwise Judge（经 model_router，EvaluatorVersion 版本化；ADR-09） |
| 3B2 | **Eval-prod 背离监控**（F遗-3；3C/3D 准入条件）+ 回归基线库 + A/B 层接注册表事实（F遗-8） |
| 3B3 | Reward Platform：RewardSpec/Version + 首个模板公式 + L-X 纳保（ADR-10）+ Reward Consistency Test |
| 3B4 | Failure Mining：taxonomy 枚举 + fact_failures 聚类窄通路 + Hard Example 入回归集 |
| 3B5 | Human Feedback：标注任务表 + 工作台通道（驳回样本自动入 Preference 池） |
| 3B6 | Benchmark/仿真：90 天 sim 报告（F-25 已有证据）纳入定期回归 + 仿真场景库扩充（含 SEO 域接 C 层）+ Latency Eval |

**出口验收**：evaluation generated→reward calculated→failure identified 三步通；背离监控在线（有告警实例或空报告）；gate 覆盖 prompt/model/playbook/tool 100%。

### 19.3 批次 3C · Optimization Platform（8 周）

范围 = §45 3C 全项：Prompt / Workflow / Tool / Routing / Memory / RAG / Planning / Agent Policy。

| 组 | 内容 |
|---|---|
| 3C0 | OptimizationJob 统一接口（ADR-12）；L-A/L-B 现有通路迁入为前两个实现 |
| 3C1 | Prompt：L-B 接真实 LLM 生成变体；Few-shot Optimizer 窄通路 |
| 3C2 | L-C 通路（`structure_path.py` 已有，F-18/29）**迁入统一 Job + 接真实失败簇/结算证据 + shadow 验证例** · Workflow/Planning Optimizer 窄通路 |
| 3C3 | L-D 通路（`code_path.py` + 真沙箱桥接已有，F-15/29）**迁入统一 Job + 重复序列检测接 fact_tool_calls + 验证例**（sandbox_passed 已由沙箱回写，自申报口径复核） |
| 3C4 | Routing：bandit 推广到剧本阈值 + Model Router Optimizer 离线搜索；Cost/Latency Optimizer 并入 |
| 3C5 | Memory/RAG/Context Optimizer 窄通路（ContextStrategy 接线 runner——治六值对象断裂的最后一处） |
| 3C6 | 注册表收尾（**首日核实转-2：生产 Runner 消费哪张表**；绑最后 1 个 handler + 旧表转 Deprecated）· Runner 完整统一（Run 模型解耦 + effect_signals 声明——二期自认「最后一公里」；旗标已开，每改必带回归）· **转-5 L-X 存储层加固 + human_confirmed 留痕（转-4，随 3C0 统一 Job 落）** · Eval/Playbooks/Rsi 工作台前端（三页仍缺） |

**出口验收**：optimizer creates candidate→candidate evaluated 两步通；L-A/B/C/D 各 ≥1 例经 gate（补齐二期出口欠账）；第二 domain（SEO）接入 optimizer 0 行引擎改动。

### 19.4 批次 3D · Experiment Platform（6 周）

范围 = §45 3D 全项：Shadow / Canary / A-B / Bandit / Promotion / Rollback / Drift。

| 组 | 内容 |
|---|---|
| 3D0 | Experiment Service 五表 + 分流（ADR-13）+ Assignment Test |
| 3D1 | 永久 holdout + guardrail 自动停（复用 guard_metrics） |
| 3D2 | Shadow 落表统计 · Canary/Progressive rollout 状态机 · A/B 显著性分析 · MAB 模式 |
| 3D3 | Promotion/Rollback 执行器（§41 六操作；版本表为前置） |
| 3D4 | Drift Detection 九类检测器 + Detect→Alert→Eval→Candidate 响应链 |

**出口验收**：experiment validates→production promoted 两步通 → **优化环（§50 第一环）整环在 prod 走通 ≥1 次（candidate 可为 L-A/L-B 级），全程 lineage 可反查**。

### 19.5 批次 3E · Dataset & Training Platform（10 周）

范围 = §45 3E 全项：Dataset Factory / Synthetic Data / SFT / Preference / Distillation / Reward Model（+ 承载其依赖的 Model Registry/Eval/Deployment，能力 24–26）。

| 组 | 内容 |
|---|---|
| 3E0 | Dataset Registry + Factory 管线（Filtering→Privacy→Dedup→Quality→Labeling→Eval→Version；ADR-07/08）+ consent/leakage 硬闸测试 |
| 3E1 | 13 类 Dataset 类型全部注册（§14 清单），首批物化四类：SFT / Preference / Distillation / Regression；八项数据集能力（Lineage/Version/Diff/Split/Quality/Policy/Retention/Export）全落 |
| 3E2 | Synthetic：四生成器 + 双模拟器接入，六字段标记断言；先供 Eval 集 |
| 3E3 | Model Registry 八实体 + 外部模型入册 + router 接 Registry（ADR-17）；Model Eval 基准集准入；serving 经网关（ADR-18） |
| 3E4 | Trainer Adapter 双态（ADR-14/15/16）+ SFT/Preference 管线至「可复现训练」 |
| 3E5 | **蒸馏窄通路端到端**（§11.4）+ Model/Dataset Lineage 全串 + Reproducibility/Model Regression Test |
| 3E6 | Reward Model 管线（§23）：Preference→Reward Dataset→训练→Reward Eval→RM Registry |

**出口验收**：**训练环（§50 第二环）窄通路走通 1 次**：自产蒸馏模型经 Model Eval 过 gate、入 Registry、挂 Gateway、shadow 服务真实任务质量不低于基线；训练可复现测试绿。

### 19.6 批次 3F · Policy Learning（6 周）

范围 = §45 3F 全项：RL / Process Reward / Tool Policy / Planning Policy / Routing Policy。RL 受限路径一条（Tool Selection 或 Routing，bandit→contextual bandit→离线 RL）；Process Reward 从契约到训练消费；策略产物过 gate 进 shadow。**出口**：一个策略学习产物在 shadow 验证有效。

### 19.7 批次 3G · Continuous Intelligence（6 周）

范围 = §45 3G 全项：Continuous Eval / Continuous Training / Continuous Optimization / Auto Candidate / Auto Experiment / Controlled Auto Promotion。五触发器执行（ADR-19）；L4 在 sim+白名单租户完成一次完整自动循环（提案→eval→实验→晋级），全程可回放；自动部署速率绑定环境反馈速率（二期限速规则延伸到持续训练）。**出口**：L4 受控闭环 ≥1 次；L5 Policy 表达 + 拦截测试完成（保持关闭）。

### 19.8 批次 3H · Hardening（6 周）

范围 = §45 3H 全项：Scale / HA / Cost / Security / Governance / Disaster Recovery / Benchmark / Load / Chaos。亿级轨迹推演压测分区与保留策略；Kafka KRaft/RF/ACL 与 Doris 副本评估；数据面安全复审（S3 策略、消费者最小权限）；DR 备份恢复演练；Chaos 故障注入（消费者/Doris/训练中断）；治理审计（consent 拦截、删除级联、跨租户零泄漏）；Cost Intelligence 完整口径。**出口**：§20 全部指标绿。

### 19.9 任务规格模板（输入文档 §47 全字段，批次计划中每任务必填）

```
TASK-ID:                Phase: 3   Batch:   Bounded Context:   Aggregate:
Goal:                   Why:
Current State:          Target State:
Domain Rules:           Schema:            API:               Events:
Dependencies:           Backward Compatibility:               Migration:
Tests First:            Failure Cases:     Performance Requirement:
Security:               Tenant Isolation:  Observability:     Metrics:
Feature Flag:           Rollback:
Acceptance Criteria:    Definition of Done:
```

固定附加约定：Failure Cases 必含「新增枚举值/去约束后的全仓判据扫描」（二期五次「静默做错事」模式的预防性检查）；Tenant Isolation 必含 env 维度；Feature Flag 命名沿 `config.py` 现有前缀风格。

## 20. Phase 3 Definition of Done（输入文档 §50，两条闭环缺一不可）

三期不以「Doris 跑起来了 / 训练了一个模型 / Agent 能改 Prompt」为完成。真正 DoD：

| 闭环 | 全序列 | 验收 |
|---|---|---|
| **优化环** | Agent executes → Trajectory captured → Outcome correlated → Doris/Lake available → Evaluation generated → Reward calculated → Failure identified → Dataset generated → Optimizer creates candidate → Candidate evaluated → Experiment validates → Production promoted → New production data ↺ | prod 整环 ≥1 次，全程 lineage 反查可答五连问（3D 末达成，3G 自动化） |
| **训练环** | Trajectory → Dataset Factory → SFT/Preference/Distillation/Reward/RL → Model Registry → Model Eval → Deployment → Agent Runtime → Trajectory ↺ | 蒸馏窄通路端到端 ≥1 次，产物在 shadow 不低于基线（3E 末达成） |

平台出口指标：

| 平台 | 指标 | 目标 |
|---|---|---|
| Data | 事件进 Doris 端到端延迟 / 轨迹 context_digest 完整率 / PG↔Doris 对账 | ≤5min / ≥95% / 100% |
| Outcome | 到期决策 24h 结算率 | ≥99% |
| Eval | 四类改动 gate 覆盖 / 背离监控在线 | 100% / ✅ |
| Optimization | L-A/B/C/D 各 ≥1 例经 gate 且 shadow/prod 验证 | ✅ |
| Experiment | 永久 holdout 生效 / guardrail 自动停演练 / 晋级回滚可回放 | ✅ / ✅ / ✅ |
| Training | 可复现性测试 / 蒸馏单位成本降幅 | ✅ / ≥10× |
| Governance | consent 拦截 / 删除级联演练 / 跨租户泄漏 | 100% / ✅ / 0 |
| Lineage | 五连问一键可答 | ✅ |
| **数据中台**（v2.2） | 指标口径唯一（Data API 与 SignalSpec 同指标出数一致）/ 统计端点走 Data API / DQ 规则覆盖核心表 | 测试断言 / 12/12 且 PG 直查 grep→0 / ✅ |
| **Agent 接入控制面**（v2.3 / 3J） | 应用/能力/数据源/连接器/绑定 Authority 唯一 / secret_ref 与最小权限 / MAPstore + mock 行业接入 / Console 审计撤销 | 0 重复 Authority / 0 裸凭据 / ✅ / ✅ |
| 安全 | 触碰 Protected Core（§32 全清单）拦截率 | 100%（有测试） |

## 21. 风险登记与最终设计原则

| 风险 | 等级 | 缓解 |
|---|---|---|
| 🔴 数据面资源不落地（3A0-1 悬空则全线阻塞） | 高 | 第一周定案启动；期间本机 compose 单节点 Doris 先行表模型开发 |
| 🔴 范围体量（40 能力 × 8 批次） | 高 | 深度分级显式（完整/窄通路/契约先行，全部对应 §3 允许的灰度态，**不推迟契约与 Schema**）；批次准入判据沿二期惯例 |
| 🔴 Eval 骗人而不自知 | 高 | 背离监控（3B2）为 3C L-C 以上与 3D prod 实验的硬性准入条件 |
| 🔴 治理违规（无 consent 数据入训练） | 高 | P3 字段先行 + 构建期硬闸 + 拦截测试；历史无 consent 数据显式弃用 |
| 🔴 schema 演进重蹈「静默做错事」（二期五次） | 高 | §19.9 固定约定：新枚举/去约束必做全仓判据扫描；消费者对未知枚举 fail-loud |
| 🟠 分析迁移撕开租户过滤漏洞（C-5 先例） | 中 | 每查询显式租户谓词 + 对照测试；3H 安全复审 |
| 🟠 Doris 运维复杂度 | 中 | 单节点起步、冷数据下沉 MinIO、备份演练 3H；数据面故障不伤交易面（ADR-01） |
| 🟠 训练环 ROI 不达（蒸馏不及基线） | 中 | 首条通路选判定最客观的分类任务；不达标时数据管道投资仍成立（L-E 正确期待） |
| 🟠 双闭环缺 prod 流量喂养（二期 prod 指标未验收的延续） | 中 | sim/shadow 先行；优化环验收允许 L-A/L-B 级 candidate |
| 🟠 指标口径迁移期双源打架（v2.2）：端点迁移中 PG 旧口径与 Registry 新口径并存 | 中 | 逐端点新旧对照测试后切换；差异先修口径再迁移，不带病切；SignalSpec 换源放最后（agent 行为最敏感） |
| 🟠 多行业接入边界失控（v2.3 / 3J）：各 X 应用自行存凭据、直连数据库或复制 binding 事实 | 中 | Agent Control Plane 单一 Authority；Manifest/Connector 契约先行；secret_ref、allowlist、租户/env/scope 门禁；Admin/ERP 只消费 Agent API |
| 🟡 事件总线合一影响 SSE | 低 | Kafka 为新增 sink，Redis 通道不动；影子对比两周再切下游 |

**最终设计原则（输入文档 §51 照抄执行）**：三期宁可「能力先完整、高级功能先关闭」，不要「核心 Contract 先做残缺、以后重新迁移整个数据平台」。每个 Contract 设计时自问：**「如果 MAP 未来达到亿级 Trajectory、多 X 应用、多租户、多模型、自训练、自优化，这个 Contract 是否仍然成立？」**——本规划中所有 Schema（事件 v3、轨迹、样本治理字段、lineage 边表、Registry 实体）均按此标准设计；答案为否的项（如 payload 黑盒、无 env 事件、无版本 AgentDef）全部列入 3A 立即修正。

---

## 附 A：立即可动的五件事（3A 组 0 第一周）

1. **3A0-1 拓扑重估 + 数据面资源**——唯一外部关键路径，出 ADR-01。
2. **3A0-2 「0 行引擎改动」判据 + 引擎不变量进 CI**——SEO pack 已入库（F-14），但判据只活在提交信息里，没有 CI 断言就守不住下一次改动。
3. **3A0-5 结算器窄通路**——学习链断点每多一天，过期样本多一天。
4. **3A0-3 事件 schema v3 定稿**——历史不可补采，结构定错全下游重跑。
5. **3A0-4 版本表迁移**——`instructions` 每被覆盖一次丢一个版本。

## 附 B：本规划的证据来源

| 结论 | 位置 | 层 |
|---|---|---|
| 轨迹归档生产级、context_digest 留空、verdict 不回填 | `platform_services/trajectory_archive.py:38-174`（:76-79,:86-88）、`scheduling/scheduler.py:500-520` | 数据 |
| Outcome 结算器不存在 | `scheduler.py` 无 settle job；grep DecisionOutcome 仅 models/docstring | 数据 |
| decision 两表生产级（含 feeds_rsi） | `domain/models.py:314-403` | 数据 |
| Eval 三层引擎级完整、无持久化/API | `engine/eval/{runner,e2e,change_gate,held_out}.py`；`app/api/` 26 文件无 eval/rsi 路由 | 智能 |
| Judge/Reward/Experiment/Registry/Training 零存量 | 全仓 grep 无业务命中；requirements 无 torch | 智能 |
| L-X/限速/守护指标生产级 | `rsi/guard.py:23-76`、`pacing.py:84-108`、`guard_metrics.py:71-102` | 门禁 |
| L-A/B/C/D 四层窄通路齐、无 prod 验证例 | `engine/rsi/{text,structure,code,model}_path.py`（F-13/18/15/28/29） | 智能 |
| 断裂收窄：EvidenceRecord 接线、gate 结论/Context 仍无落库 | F-23/24/27/28 提交；`harness/context.py:9-10` 头注仍在 | 智能 |
| Loop flags 默认全关 | `config.py:263,271,286,298` | 智能 |
| AgentDef/WorkflowDef/Skill 无版本 | `domain/models.py:522-535,1545-1567,512-520` | 血缘 |
| 两条事件总线不通 | `services/shop_erp/events.py:106-108` vs `eventbus/bus.py:53-71` | 数据 |
| Avro payload string、无 env | `eventbus/schemas.py:12` | 数据 |
| risk-metrics 24h 即焚无 sink | `kafka_client.py:24`、`risk_consumer.py` | 数据 |
| ops_metrics 零起点、无物化视图 | grep MATERIALIZED 0 命中；`docs/phase2/batch0-plan.md:386` | 数据 |
| Doris/CDC 零存量；PG 未开 logical | 全仓 grep；`backend/deploy/postgres-init.sql` | 数据 |
| 分析全走 PG 直查；stats_trend 旁路 RLS | `services/shop_erp/api.py:4635-4742,4690` | 数据 |
| 拓扑定案与重估条件 | `docs/phase2/decisions/topology.md`（T-BIZ4） | 工程 |
| SEO pack 已入库、0 行引擎改动（CI 断言仍缺） | F-14（`48f3786`）；`ci.yml` grep engine/seo → 0 | 流程 |
| 背离监控缺失 | grep divergence/背离 → 0 | 智能 |
| F-1..F-30 完成态与残留（seal 15/16、flags 默认关） | git `455da05`..`29d45f5`；`assembly.py` UNBOUND_TOOLS→1；`config.py:263-298`、`workflow.py:1510` | 流程 |
| model_router 生产级（ε-greedy） | `runtime/model_router.py:169-320`（:237-241） | 智能 |
| retrieval 无事件信号 | runner 无 retrieval.* 事件；memory 检索为普通 tool.call | 智能 |
| 迁移 head 0108；测试 158 文件/~1394 例 | `alembic/versions/20260815_0108_b2b.py`；`backend/tests/` | 工程 |
