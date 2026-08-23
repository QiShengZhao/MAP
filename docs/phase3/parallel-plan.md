# 三期并行开发排布（泳道 · 边界 · 握手契约）

日期：2026-08-23（v2.3，新增 3J Agent Integration & Control Plane；基于二期正式结项 `docs/phase2/decisions/phase2-closure.md`）
上游：`docs/phase3/plan.md` v2.3 · `batch3A..3J-plan.md` · 二期并行事故复盘（B0：并行会话 15 分钟窗口互相覆盖三处修改；迁移号 0078 撞车改挂 0079）
适用：多条并行线（人或并行 Claude 会话）同时推进三期时的**边界与协作协议**。各批次计划的任务定义不变，本文只回答三件事：**谁改哪些文件、什么时候可以并行、跨线怎么握手**。

> 三条铁律（来自二期真实事故，不是假设风险）：
> ① **目录即边界**——每条泳道独占一组目录，越界改动 = 事故，不是效率；
> ② **热点文件按 §3 协议走**，其中迁移号必须先在 §4 预分配表登记再占用；
> ③ **跨泳道只消费冻结后的接口契约**（§5），未冻结就要用 = 先冻结再动工，不许按猜测开发。

---

## §1 五条泳道（目录所有权）

| 泳道 | 职责 | **独占目录/文件** | 主要批次任务 |
|---|---|---|---|
| **D · 数据线** | 事件总线、Doris/Lake/Flink、数仓分层、指标、Data API | `backend/app/eventbus/` · `backend/flink/` · `backend/app/analytics/`（新建：ddl/ingest/metrics/service）· `platform_services/trajectory_archive.py` · MinIO 桶策略 | 3A1–3A4 · 3A5-2 · 3A7 · 3I 全部 · 3H0/3H1 数据面 |
| **P · 平台线** | 持久化服务：结算器、EvalRegistry、Experiment Service、Dataset/Model Registry、Governance、lineage | `backend/app/intelligence/`（新建：outcome/experiment/dataset/training/models/governance 子包）· `domain/` 新模型文件（§3-1）· `api/` 新路由文件 · `scheduling/`（注册器改造后各 job 归各线） | 3A0-4/5/6/8 · 3A6 · 3B0/3B2-2/3B3/3B5 · 3D 全部 · 3E0/3E1/3E3 · 3G |
| **A · Agent 接入线** | Agent Control Plane、应用/能力/数据源/连接器/绑定、接入策略与 Agent API | `agent/control_plane/`（canonical）· `agent/api/` 控制面路由 · Agent-owned migration/db binding；不得把控制面事实放回 ERP/Admin | 3J0–3J5/3J7–3J8 |
| **E · 引擎线** | engine 域：eval/rsi/loop/registry、OptimizationJob、策略学习、runner | `backend/app/engine/` · `backend/app/packs/` · `execution/` · `runtime/model_router.py` | 3A5-1 · 3B1/3B2-3/3B4/3B6 · 3C 全部（含结转 4/5 项）· 3E4/3E5/3E6 训练管线 · 3F 全部 |
| **F · 前端线** | 工作台页面与报表前端 | `webfront/` 全部 · `backend/app/static/`（构建产物） | 3B0-4（EvalPage）· 3C6-4（Playbooks/RsiPage）· 3I5-2（DataCatalogPage）· 3I6-1 前端 · 3J6 Agent Console |
| **G · 治理/工程线** | CI 断言、DQ、retention/删除级联、审计演练、文档收口、ADR 汇编 | `.github/workflows/` · `backend/tests/` 跨线套件（对账/隔离/拦截）· `docs/phase3/`（ADR/evidence） | 3A0-2 · 3A0-7 文档 · 3I4 · 3H2/3H3/3H5 · 各批次拦截测试复核 |

人力配置与工期（总量 ≈ 345 人日）：
- **4 条常驻线（推荐：D+P+E+A 常驻，F/G 按波次插入）**：总工期 ≈ 关键路径 49–53 周（3A→3B→3C→3D→3I→3J→3G→3H），3E/3F/前端旁路填满；
- **2 条线**：D 与 P 合并，≈ 48–52 周（plan §19 口径）；
- 单线勿并行——按批次串行走，本文不适用。

## §1b 二期结项 7 结转项的泳道归属（phase2-closure.md，2026-08-17）

> 背景：结项验收确认**六个引擎旗标已生产打开**——门禁类结转项因此是「prod 正在裸奔的洞」，优先级高于常规排期。

| # | 结转项 | 归属 | 泳道 | 备注 |
|---|---|---|---|---|
| 转-1 | Saga 补偿成功率度量（当前零统计） | 3A5-1 增发 saga 补偿结果事件 + 3I0 注册指标 | E→D | 事件先行（不可追溯项性质） |
| 转-2 | 生产 Runner 是否已切统一注册表消费——核实，未切则接线 | 3C6-1（原任务已覆盖，开工首日先核实） | E | 结项文档明言「未经验证」 |
| 转-3 | RSI 四窄通路「prod 验证有效」（真实流量走完全程 + 证据链核验） | 3C 出口验收 #2（原判据已含） | E | 依赖真实 agent 流量，不硬凑 |
| 转-4 | `human_confirmed` 审计留痕（谁/何时/什么身份） | 3C0-1 统一 Job 时一并落（apply 通路的审计字段） | E+P | 复用 EvidenceRecord 形态 |
| 转-5 | L-X 拦截从自申报加固到存储层强制隔离 | 3C6 新增任务（见 batch3C v1.2）+ 3H2 复核 | E/G | 门禁不可雏形——prod 已通电，此项升急 |
| 转-6 | guard_metrics 定时消费器（现仅手动触发点） | **3A0-8（新增，随组 0 最先做）** | P | prod 旗标已开而守护指标靠手动 = 裸奔，不等 3D |
| 转-7 | 电商 prod 列指标转持续监控 | 3I0 注册 + 3I6 报表呈现 + plan §20 监控项 | D | 非任务，是监控义务 |

## §2 波次视图（什么时候谁在跑）

每波内各泳道**无共享目录**；波边界 = 集成点（全量测试 + 对账 + 批次出口项核对）。

| 波次 | 日历（周） | D 数据线 | P 平台线 | E 引擎线 | F/G 插入 |
|---|---|---|---|---|---|
| **W0 地基** | 1–2 | 3A0-3（事件 v3——**契约冻结优先**）· 3A1-1..2 · 3A2-1 | 3A0-4（版本表）· **3A0-8（guard_metrics 定时器，转-6）** · scheduler 注册器改造 | 3A5-1 预研（saga 事件含转-1） | G：3A0-2 CI · 3A0-1 决策推进 |
| **W1 数据地基** | 3–10 | 3A2-2..5 · 3A3 · 3A4 · 3A7 · 3A1-3 影子 | 3A0-5（结算器）· 3A0-6 · 3A6-1..3 | 3A5-1..2（等 H1） | G：3A0-7 batchF 文档 · 对账套件 |
| **W2 评测∥中台** | 11–18 | **3I 全部**（3I0 最先） | 3B0 · 3B2-1..2 · 3B3 · 3B5 | 3B1（Judge）· 3B2-3 · 3B4 · 3B6 | F：EvalPage（等 H5）· G：3I4 |
| **W3 优化∥数据集** | 19–25 | 3I 收尾 → 支援（DWS 扩表/实验维度占位） | **3E0/3E1/3E3** · 3D0 预研 | **3C 全部**（含转-2/3/4/5） | F：Playbooks/RsiPage · DataCatalogPage |
| **W4 实验∥训练** | 26–33 | fact_experiments 接入 · 3E Lake 侧支援 | **3D 全部** · 3E 收尾 | 3E4/3E5/3E6 · 3F 预研 | F：实验分析页 · G：拦截测试复核 |
| **W5 控制面∥持续** | 34–41 | 3J0–3J2 契约/Registry · 3H0 准备 | **3J3–3J5 + 3G 前半** | **3F 全部** | F：3J6 Console · G：3J4 安全/边界测试 |
| **W6 硬化收口** | 42–47 | 3J7–3J8 集成支援 · 3H0/3H1 | 3G 收口 · 3H3/3H6 | 3H4 | F：Console 验收 · G：3J8/3H2（含转-5 复核）/3H5 · summary.md |

关键同步点（跨线阻塞，日历锁死）：
1. **W0 末**：事件 v3 subject 冻结（H1）→ 全线按 v3 开发；
2. **W1 末 = 3A 出口**：`decision.settled` 在产（H2）→ 3B 背离监控可动工；
3. **W2 第 1 周末**：Metric Registry API 冻结（H3）→ 3D0 的 Metric 引用可设计；
4. **W2 末 = 3B 出口**：背离监控在线 → 3C 的 L-C 以上准入放行；
5. **W3 末**：EvalRegistry.candidate_id 语义冻结（H5/H7）→ 3D 实验关联开发；
6. **W4 末 = 优化环整环验收**（3D 出口）。
7. **W4/W5 交界**：3I Data API、3B 评测/治理、3D Experiment API 全冻结 → 3J0 才能冻结 Manifest/Binding 契约；未冻结不得让 X 应用自行接入。
8. **W6 末**：3J Agent Console + 控制面独立库验收 → 3G 多应用自动化与 3H 接入安全终验。

## §3 共享热点文件协议（二期事故的结构性预防）

| # | 热点 | 协议 |
|---|---|---|
| 1 | `domain/models.py`（1700 行） | **三期新表一律不进 models.py**。按 Context 建独立模型文件：`domain/intelligence_models.py`（P）、`domain/metrics_models.py`（D）、`domain/version_models.py`（P）——`rsi_models.py`（F-28）已开先例。存量表只加列不改列，加列前在 §4 声明 |
| 2 | `alembic/versions/` | 迁移号**先登记 §4 再占用**；撞号照二期惯例改挂并在批次计划记录 |
| 3 | `config.py` | 每泳道一个专属注释段（`# --- lane D flags ---`），只在自己段内追加；**不改既有默认值**（prod 旗标已开，默认值变更 = 行为变更，走对应批次任务 + 部署记录） |
| 4 | `scheduling/scheduler.py` | W0 由 P 线一次性改为**注册器模式**（`scheduler_registry.register(job)`，各线在自己包内注册）；此后任何线不再直接编辑 scheduler.py |
| 5 | `services/shop_erp/api.py`（6299 行） | **只有 D 线可动**，且只删不加（统计端点迁 Data API 后删除）；其余线 hands-off |
| 6 | `infra/db_bindings.py` | 追加式登记，行末注明泳道与任务号；每波集成点统一 review |
| 7 | `execution/runner.py` / `workflow.py` | **E 线独占**；P/D 需要 runner 发新事件时提需求给 E 线，不直接改。注意：**prod 旗标已开**，runner 改动不再有「flag 关着兜底」，每次改动必须带回归（90 天 sim 快照级） |
| 8 | `packs/` 域包 | E 线独占；「0 行引擎改动」CI 判据同时保护 `engine/`（G 线断言） |
| 9 | `webfront/` | F 线独占；后端 API 冻结前用 mock 契约开发（§5） |
| 10 | 提交纪律 | 沿二期协议：提交前 `git log --oneline -3` + `git status` 确认边界；工作树混入他线文件 → 停下协调，**不整树提交**（B0 事故根因）。另：工作区现存 workbuddy/ 整目录未提交删除——**删 `wb_admin.py` 会永久搞死 `test_shop_i18n`**，处置前先与用户确认 |
| 11 | `docs/phase3/` 本目录 | 规划文档改动单独提交（`docs(phase3): ...`），不与代码混提 |
| 12 | 🔴 **`git stash` / `git checkout --` / `git reset` 一律禁止** | 共享工作树里这些命令**会连带卷走其他会话的未提交改动**——2026-08-17 真实发生：domain-events 会话 stash 后，仍在运行的 3A4 会话的 flink 改动被退回 HEAD（所幸对方重做且更完整，无净损失，stash@{0} 留作安全网）。要临时收起自己的改动：**复制到 scratchpad**，不要动 git 索引。要看干净版本：`git show HEAD:<path>` 输出到临时文件，不要动工作树。 |

## §4 迁移号预分配（head = `0110`，2026-08-17 重定基线 by 3B 会话）

> ⚠️ **基线修正（2026-08-17，3B 会话勘察发现）**：本表初版声称 head=0108，实况是
> `0109`（rsi_deployment_records，F-28，commit 9dc8f24）与 `0110`（notification_idem_channel，
> B-E-1，commit 8f82f0a）**早已占用**（链条 0107→0108→0109→0110）。原表全部预留号 +2 顺延如下。
> A 会话（3A）如已按旧表开工 0109/0110，落地前必须改号并回写本表。

| 号段 | 泳道 | 用途 | 状态 |
|---|---|---|---|
| 0109 | — | rsi_deployment_records（二期 F-28） | **已用** 9dc8f24 |
| 0110 | — | notification_idem_channel（二期 B-E-1） | **已用** 8f82f0a |
| 0111 | P | 3A0-4 版本表四张（agent/workflow/skill/playbook） | **已用（本任务）**（down_revision=0117——链条 0110→0117→0111→0116 单头，号序≠链序，验收校准见迁移文件内注释） |
| 0112 | P | 3A0-6 治理字段 + training_consent | **已用**（`tenant_policies` 加 `training_consent` 列；down_revision=0115——链条 0110→0117→0111→0116→0137→0115→0112 单头。落地时先挂 0137（当时实测 head），随即与同一工作树内并行的 3A0-8b 会话（0115，同样挂 0137）撞出双头，按「后落地者重挂」协议改挂 0115 之后收敛，见迁移文件内注释） |
| 0113 | P | 3A6-1 lineage_edges | **已用**（`20260817_0113_lineage_edges.py`，down_revision="0114"——落地时实测 head 已是 0114（3A1-2 与本任务并行落地，见 0114 行记录：其落地时 0113 尚不存在，故它先挂到了当时的 0140，随后本迁移落地时真实 head 已变成 0114，本迁移据此挂载，`python -m alembic heads` 单头输出 = 0113，链条 0108→…→0140→0114→0113）。号序≠链序已成惯例。本任务未提交 git，提交号留待用户/后续流程接手） |
| 0114 | D | 3A1-2 outbox 加 `kafka_published_at` 列 | **已用**（3A1-2，`20260817_0114_domain_events_kafka_published_at.py`，down_revision="0140"——任务书原文预期挂 0113（3A6-1 lineage_edges 并行落地），但落地时实测 0113 在本 worktree 不存在、真实 head 是 0140（`python -m alembic heads` 单头输出，链条 0108→…→0119→0140，见该文件内 docstring 与本表逐行「已用」记录），号序≠链序已成惯例，故按当时真实 head 挂载；若 0113 后续落地，按「后落地者重挂」协议改链并回写本表，见 0114 迁移文件内注释） |
| 0115 | P | 3A0-8b GuardTarget 持久化（`guard_targets`）+ 外生冲击持久化（`exogenous_shocks`，顺手处理 settler.py 同款零调用方问题） | **已用**（3A0-8b，`20260817_0115_guard_targets.py`，down_revision="0137"——验收当日实测真实 head 为 0137，链条 0108→0109→0110→0117→0111→0116→0137 单头，非号段表面顺序暗示的 0114；号序≠链序已成惯例。0112（3A0-6）随后重挂到本迁移之后收敛双头，链条现为 0137→0115→0112，见 0112 行内注释。本任务未提交 git，提交号留待用户/后续流程接手） |
| 0116 | P | 3A0-5 Outcome 结算器窄通路：decision_outcomes 加 window 列（+ Unique(decision_id, window)） | **已用**（3A0-5，down_revision=0111——0111 若尚未落地，验收时需按当时真实 head 调整并回写本表） |
| 0117 | P | 3B0-1 EvalRegistry 表组（六表） | **已用** b3cc887（down_revision=0110） |
| 0118 | P | 3B3-1 reward_specs（单表并版本） | **已用** 91a4385（down_revision=0112；预挂 A 链顶策略首次全程无撞车落地，链条单头 head=0118 已验） |
| 0119 | P | 3B5-1 annotation_tasks | **已用** 7249581（down=0138，链单头 head=0119 已验） |
| 0120 | E | 3B4 failure 辅助表（如需） | 预留 |
| 0121–0123 | D | 3I0 Metric Registry · 3I4 DQ 结果表 · 3I5 catalog（如落 PG） | 预留 |
| 0124–0125 | E | 3C0 OptimizationJob/Candidate 表（含转-4 审计字段） | **0124 已用**（3C0-1，两表一并建：optimization_jobs + optimization_candidates；down=0113 实测链头，链单头 head=0124 已验）；0125 未动用仍预留 |
| 0126 | E | 3C 缓冲（转-5 存储层隔离如需表） | 预留 |
| 0127–0129 | P | 3D 实验五表 + holdout 成员表 | 预留 |
| 0130–0134 | P | 3E Dataset Registry 四表 · Model Registry 八实体 · Training 元数据 | 预留 |
| 0135 | E | 3F 策略表（如需） | 预留 |
| 0136 | P | 3G 触发器/白名单表 | 预留 |
| 0137 | P | 3B0-2 eval_cases 存量回填（数据迁移） | **已用** 1fcb6bf+5b5b9a4（down=0116——初版挂 0117 与 0111 分叉双头，后落地者重挂 A 链顶；⚠️ 0116/0111 落 main 前此链在纯 git 历史上悬空） |
| 0138 | P | 3B2-1 eval_registry_divergence_reports | **已用** f4edfbc（down=0139，链单头 head=0138 已验） |
| 0139 | P | 3B3-2 reward_records（PG 暂存，3E 前） | **已用** 71d3b15（down=0118，链单头已验） |
| 0140 | P | 3B5-3 preference_pairs（PG 暂存，§34 治理字段） | **已用** 15b86b5（down=0119，链单头 head=0140 已验） |
| 0141–0144 | A | 3J0 Agent Control Plane（Application/Capability/DataSource/Connector/Binding/AccessPolicy，按实际落表数量使用） | 预留；Agent-owned `agent_control`，占用前回写迁移文件与提交号 |
| 0145+ | — | 自由池（占用前回本表登记） |  |

规则：占用时把「预留」改为「已用 + 提交号」；并行会话看到状态不符先协调再动；跨号段借用必须改本表，不许口头。

## §5 跨泳道握手契约（stub-first：消费方按冻结契约开发，不等生产方完工）

| # | 契约 | 生产方 → 消费方 | 冻结时点 | 冻结物 |
|---|---|---|---|---|
| H1 | 事件 schema v3（RUN_EVENT_V3 / DOMAIN_EVENT_V1，含转-1 saga 结果事件） | D → 全部 | W0 末 | Schema Registry subject + `eventbus/schemas.py` |
| H2 | `decision.settled` 事件体 + `feeds_rsi` 语义 | P → E / D / 3B | W1 中（3A0-5 定稿即冻） | 事件 Avro + `DecisionOutcome` 列语义注释 |
| H3 | Metric Registry API（指标名+维度+窗口取数） | D → P（3D Metric）/ E（SignalSpec 换源）/ F（报表） | W2 第 1 周末（3I0-1） | `analytics/metrics/` 接口签名 + 首批指标名清单 |
| H4 | Data API 端点契约 | D → F / X 应用 | W2 中（3I2-1） | OpenAPI 片段 + 谓词注入语义 |
| H5 | EvalRegistry 实体与 API（含 candidate_id 可空外键） | P → E / F / 3D | **已冻结 2026-08-17**（3B0-1/3B0-3 合入，b3cc887+18d775a） | `domain/eval_models.py`（六表）+ `api/routes_eval.py`（/v1/eval/*，require_platform_admin；run 响应三率 float\|null=样本不足语义；candidate_id 可空已线贯 trigger_run）。冻结后改动=变更单进 ADR 待决项 |
| H6 | RewardSpec 计算接口（版本化、L-X 内） | P → E / 3E | **已冻结 2026-08-17**（91a4385+71d3b15+3a025d6） | `engine/reward/contracts.py`（ProcessRewardSignal+ProcessRewardProvider；step 形态刻意留 dict 待 3F 定稿）+ `intelligence/reward/compute.py` 签名 + `reward_repo.apply_reward_update`（凭据强制+expr↔terms 一致性校验）。冻结后改动=变更单进 ADR 待决项 |
| H7 | OptimizationJob/Candidate 状态机（含转-4 审计字段） | E → P / F | W3 第 1 周 | `engine/` 契约 dataclass |
| H8 | lineage_edges 写入约定（edge_type 全枚举） | P → 全部写入方 | W1 中（3A6-1） | 枚举 + 写入 helper |
| H9 | Experiment Assignment 接口（按单元取臂） | P → E / D | W4 第 1 周 | `intelligence/experiment/` 协议 |
| H10 | Model Registry 解析接口（router 从 Registry 取模型） | P → E | W3 末（3E3-1） | 解析函数签名 + 回落语义 |
| H11 | DQ 质量分读取接口 | G/D → P（Dataset Factory） | W2 末（3I4-1） | 质量分查询函数 |
| H12 | Trainer Adapter 协议（api/local 双态） | E → P（TrainingJob 编排） | W4 第 1 周（3E4-1） | Protocol 类 + 元数据字段 |
| H13 | Agent Integration Contract（Manifest/Capability/Connector/Binding） | A → F/P/E/G/X 应用 | W4/W5 交界（3J0） | 版本化 DTO/OpenAPI + secret_ref/tenant/env/scope 语义；Agent API 是唯一接入面 |

违约处理：契约冻结后要改 = 变更单（记入对应 ADR 待决项），消费方确认后同步改；**不许静默改签名**（「静默做错事」在接口层的变体）。

## §6 各批次内并行细化

### 3A（W0–W1，三线全开）

| 并行轨 | 任务 | 线 |
|---|---|---|
| 轨1 事件与总线 | 3A0-3 → 3A1-1..3 | D |
| 轨2 Doris/Lake/Flink | 3A2-1 →（等 H1）3A2-2..5 · 3A3 · 3A4 · 3A7 | D |
| 轨3 结算与版本 | 3A0-4 → 3A0-5 → 3A0-6 → 3A6-1..2 · **3A0-8（转-6，最先）** · scheduler 注册器改造 | P |
| 轨4 runner 信号 | 3A5-1（含转-1 saga 事件）..3A5-2（等 H1） | E |
| 轨5 CI/文档 | 3A0-2 · 3A0-7 | G |
| **串行硬链** | 3A0-3(H1) → {3A1, 3A2-3, 3A5}；3A0-5(H2) → fact_outcomes；3A0-4 → 3A6-1 | — |
| 热点 | scheduler 注册器（P，W0 一次性）；`api.py` 三端点（D，3A6-3） | §3 |

### 3B ∥ 3I（W2，四线全开）

| 并行轨 | 任务 | 线 |
|---|---|---|
| 轨1 Eval 持久化 | 3B0-1..3 → H5 冻结 | P |
| 轨2 Judge/失败挖掘 | 3B1 · 3B2-3 · 3B4 · 3B6（开工先复核 commerce suite held-out 空集问题） | E |
| 轨3 背离/Reward/标注 | 3B2-1..2 · 3B3 · 3B5（同线排序：3B0 先） | P |
| 轨4 数据中台 | 3I0（最先，H3）→ 3I1 → 3I2（H4）→ 3I3 → 3I5 → 3I6；3I1-3 换源放最后 | D |
| 轨5 前端 | EvalPage（等 H5）· DataCatalogPage（等 H4） | F |
| 轨6 DQ | 3I4（等 3I1-2） | G |
| **跨轨约束** | 3B2-1 需 H2 在产数据；3I0 冻结前 3D 预研不许定 Metric 结构 | — |

### 3C ∥ 3E 前半（W3）

| 并行轨 | 任务 | 线 |
|---|---|---|
| 轨1 统一 Job 与四层验证例 | 3C0（含转-4 审计留痕）→ 3C1/3C2/3C3（互相独立可再分）→ H7 冻结 | E |
| 轨2 bandit/Context | 3C4 · 3C5（rsi/ vs loop/harness 子目录，可第二会话） | E |
| 轨3 收口与加固 | 3C6-1（**开工首日先核实转-2：生产 Runner 消费的是哪张注册表**）· 3C6-2（Runner 完整统一：Run 模型解耦 + effect_signals 声明——二期自认的「最后一公里」）· **转-5 L-X 存储层加固** | E |
| 轨4 Dataset/Model Registry | 3E0 → 3E1 · 3E3 → H10 冻结 | P |
| 轨5 前端 | Playbooks/RsiPage（等 H7） | F |
| **排他** | 轨2 的 3C5-1（ContextStrategy 接线）与轨3 的 Runner 改动都动 `execution/`——同一会话串行，禁止两会话同时改 runner；**prod 旗标已开，runner 每改必带回归** | — |

### 3D ∥ 3E 后半（W4）

| 并行轨 | 任务 | 线 |
|---|---|---|
| 轨1 实验平台 | 3D0（等 H3/H5）→ 3D1..3D4 → H9 | P |
| 轨2 训练与蒸馏 | 3E4（H12）→ 3E5 → 3E6 | E |
| 轨3 数据支援 | fact_experiments 接入 · DWS variant 维度启用 | D |
| **约束** | 3D 与 3E 分属 `intelligence/experiment/` 与 `intelligence/{dataset,training}/` + `engine/`，零共享文件；3E5 蒸馏挂 Gateway 消费 H10 | — |

### 3F ∥ 3G（W5）

3F 全在 E 线（`engine/rsi/policy/` 新子包），3G 全在 P 线——天然并行；握手：3G2 引用 H7 的 Job 创建接口，3G3 消费 H9。

### 3J（W5–W6，A/P/F/G 协作；3I/3B/3D 契约冻结后）

| 并行轨 | 任务 | 线 |
|---|---|---|
| 轨1 控制面契约与持久化 | 3J0 → 3J1/3J2；Agent-owned `agent_control` 迁移与 db binding | A |
| 轨2 连接器与策略 | 3J3 → 3J4/3J5；只消费已冻结的 Metric/Data API、Experiment/Eval 契约 | A+P |
| 轨3 Agent Console | 3J6；先 mock API，契约冻结后接真实 Agent API | F |
| 轨4 MAPstore/行业样例 | 3J7；只新增 Manifest + Connector Pack，不改 `agent/engine`/`agent/execution` | A+E |
| 轨5 验收与安全 | 3J8；独立库、RLS、secret 扫描、跨租户/env/operation scope、回归 | G |
| **排他** | 控制面事实只在 A 线；ERP/Admin 只能消费 Agent API；A 线与 P 线若需共享模型，先冻结 DTO/契约，不共享 ORM | — |

### 3H（W6，全员合流）

不再并行开发新面——按 3H 计划分组认领演练与压测（3H2 含转-5 存储层隔离复核）；3J 只允许完成已冻结契约的集成收口，发现的修复项回对应泳道，硬化批次不引入新能力。

## §7 集成节奏与冲突自检

- **每波末集成点**：全量测试 + PG↔Doris 对账 + `test_db_boundaries` + 拦截测试套件 + 批次出口项核对；红了不开下一波。
- **每会话结束前**：`git log --oneline -5` 核对他线是否动了本线目录；有 → 先 rebase 协调再继续。
- **每周热点巡检**（G 线）：models.py 有无新表混入、scheduler.py 有无直改、迁移号表与 versions/ 一致性、config 段越界、**prod 旗标状态与部署记录一致性**。
- 已知测试坑（并行会话别误判为自己弄坏的）：`test_shop_i18n.py` 主树坏（wb_admin 只在旧 worktree）；`test_sandbox_local.py` Windows 收集必败；`test_shop_search.py::test_default_sort...` 偶发红（created_at 同毫秒无副键）。

## §8 本文档的维护

批次开工时由该批次负责人把本文对应波次行展开进 batch 计划排期节；泳道/热点/号段变更须改本文并在提交信息注明 `(parallel-plan)`。本文与批次计划冲突时，**边界与协议以本文为准，任务内容以批次计划为准**。
