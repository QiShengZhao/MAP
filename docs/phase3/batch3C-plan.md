# 三期批次 3C · Optimization Platform（任务级实施计划）

日期：2026-08-17（v1.2：v1.1 按 F-13..F-30 重排；v1.2 按结项 `phase2-closure.md` 修订——旗标已生产打开，灰度任务改为 Runner 完整统一与 L-X 存储层加固，并承接转-2/3/4/5）· 状态：**3C0–3C6 代码已实现并通过定向测试；外部验收未完成**
周期：**7 周** · 工作量约 **44 人日** · 需约 **1.2 人并行** · 并行边界见 `parallel-plan.md`（§6 3C 节：execution/ 排他规则）
上游：`docs/phase3/plan.md` §19.3/§9.4 · 输入文档 §16/§17/§31 · 二期 plan §2.4（RSI 层级设计）

> 前置：3B 出口全绿；**背离监控在线是本批次 L-C 以上通路的硬性准入条件**（不在线则 3C2/3C3 不得开工）。

> 状态边界（2026-08-19）：本批次代码、契约测试、前端构建、迁移静态检查与本地 90-day sim harness 已完成；0126 已在本地 Docker PostgreSQL 实迁，并以 raw SQL 负测验证 CHECK/trigger 拒绝路径。Docker 中真实 Doris/Kafka/Flink 端到端、统一注册表生产切换后的 shadow 对照、真实生产性能与两周观察仍未标绿。以下“完成”仅表示代码和本地验证已落地，不等同于真实生产验收完成。

---

## §0 现状（实测，2026-08-16 基线）

| 领域 | 现状 | 要补的缺口 |
|---|---|---|
| L-A 参数级 | 全通路（propose→outcomes→apply→gate，F-12 统一走 change_gate）；数据源为调用方注入，3A 结算器上线后接真实 `decision_outcomes` | 迁入统一 Job（3C0） |
| L-B 文本级 | 窄通路完整（谱系+人审强制，`text_path.py`）；**变体生成是确定性的，不调 LLM** | 接真实 LLM（3C1） |
| L-C 结构级 | **窄通路已建**（F-18/29：`structure_path.py` + 提案生成 + 域实例，人审强制）；缺统一 Job 迁入、真实证据源（失败簇/结算数据）与 shadow 验证例 | 3C2 |
| L-D 代码级 | **窄通路已建**（F-15/29：`code_path.py` + 真沙箱桥接，sandbox_passed 由沙箱回写）；缺统一 Job 迁入、重复序列检测接 fact_tool_calls 与验证例 | 3C3 |
| bandit | 唯一实例在 model_router ε-greedy（`:237-241`）；未推广到剧本阈值 | 3C4 |
| Context/Memory/RAG | `ContextStrategy` 可插拔但未接线 runner（docstring 自认）；RAG 无 optimizer，3A5-1 已补 retrieval 信号 | 3C5 |
| 统一 Job | 无 OptimizationJob 抽象；另有 F-28 部署历史持久化（`rsi_models.RsiDeploymentRecord`）可作 Job 执行记录的邻接件 | 3C0 |
| 工具注册表 | **生产装配 seal 16/16、`UNBOUND_TOOLS` 清零**；影子对比与旧表 Deprecated 兼容边界已编码 | 3C6 收尾（真实切流/两周观察待验） |
| Graph×Agent / Loop | agent 节点与四范式路由已建且**旗标已生产打开**（phase2-closure）；残余=Runner 完整统一的「最后一公里」：Run 模型解耦 + effect_signals 声明（二期自认）；**runner 改动不再有 flag 兜底，每改必带回归** | 3C6-2 |
| L-X / 人审 | L-X 已有引擎 guard，3C6-3 增加 PostgreSQL CHECK/trigger 存储隔离；`human_confirmed` 三要素与 EvidenceRecord 已落库；本地 Docker PostgreSQL 实迁与 raw SQL 负测已通过 | 生产环境/长期审计观察待验 |
| 操作面 | Eval/Playbooks/Rsi 专属页已接入 Console 路由；Playbooks/Rsi 只读消费真实 RSI API | 3C6（Docker/真实数据验收待验） |

## §1 准入判据

| 类 | 判据 | 任务 |
|---|---|---|
| 门禁前置 | 背离监控在线（3B2-1）+ L-X/pacing/guard_metrics 拦截测试全绿 | 开工检查 |
| 二期出口欠账 | 四层通路已建但「各 ≥1 例经 gate 且 **shadow/prod 验证有效**」仍未达——通路 ≠ 验证例 | 3C1–3C3 |
| 收编旧债 | 双写不封口每多一天，双表漂移风险多一天 | 3C6-1 |

---

## §2 组 3C0 · OptimizationJob 统一接口

| ID | 内容 | 预估 |
|---|---|---|
| 3C0-1 | 🔶 `OptimizationJob` 契约与表（Objective→SearchSpace→Candidate[]→Evaluation→Ranking，输入文档 §16 接口照落；ADR-12）；Candidate 统一实体（prompt 变体/剧本版/工具/路由策略共用）；apply 通路统一落 **human_confirmed 审计留痕（转-4：谁/何时/什么身份，EvidenceRecord 形态）** | 3d |
| 3C0-2 | L-A/L-B 现有通路迁入为前两个 Job 实现（行为不变，包一层；pacing/guard 调用点不动） | 1d |

**TASK 3C0-1 §47 要点**：Domain Rules——Job 产出的一切 Candidate 必须经 `gate_change()`（现有唯一通路）才可 apply；Ranking 依据 = Score + Reward（3B3）；Job 状态机 created→searching→evaluated→ranked→closed。Tests First：Job 不可绕过 gate 直接 apply（拦截测试）；SearchSpace 越界候选构造期报错。Failure Cases：Eval 失败的 candidate 记 failed 不进 ranking，不静默丢弃。

## §3 组 3C1 · Prompt / Few-shot（L-B 升级）

| ID | 内容 | 预估 |
|---|---|---|
| 3C1-1 | L-B 变体生成接真实 LLM（经 model_router；生成 N 变体→Eval 打分→人审确认）；PromptVariant 谱系与人审强制**不变** | 3d |
| 3C1-2 | Few-shot Optimizer 窄通路（从成功轨迹选 few-shot 例，作为 prompt 变体的一种来源） | 2d |

约定：生成用的 meta-prompt 本身版本化；每 Job 变体数上限（预算熔断复用）。

## §4 组 3C2 · L-C 结构级窄通路

| ID | 内容 | 预估 |
|---|---|---|
| 3C2-1 | 🔶 L-C 迁入统一 Job + **提案证据源切换为真实数据**（失败簇 3B4 / 结算统计——`structure_path.py` 提案生成 F-18/29 已有，现喂的不是生产证据）；提案带反对理由（Critic 反向论证，Goodhart 防护第 3 条） | 2d |
| 3C2-2 | L-C shadow 验证例：一条真实提案 人审→version+1（3A0-4 持久化表）→gate→shadow；拒绝原因回流 Preference 池 | 1d |
| 3C2-3 | Workflow/Planning Optimizer 窄通路（同一提案机制作用于 WorkflowDef，产出仅到「提案+人审」，不自动 apply） | 3d |

**TASK 3C2-1 §47 要点**：Why——通路已建（F-18/29），但证据源与验证例是空的：无真实证据的提案生成器只是形状。Domain Rules：提案必须引用证据（失败簇 ID / 结算统计），无证据提案构造期拒绝；REQUIRES_HUMAN_REVIEW 已含 L_C（`levels.py:29-31`），复用不改。Failure Cases：提案针对 L-X 受保护对象 → `assert_rsi_may_apply` 拦截（已有，加用例）。

## §5 组 3C3 · L-D 代码级窄通路

| ID | 内容 | 预估 |
|---|---|---|
| 3C3-1 | 🔶 L-D 迁入统一 Job + **重复工具序列检测接 fact_tool_calls**（生成→沙箱→gate 通路已建，F-15/29 含真沙箱桥接）+ 一条端到端验证例（真实重复序列→复合工具→注册） | 3d |

**TASK 3C3-1 §47 要点**：Domain Rules——`sandbox_passed` 已由沙箱桥接回写（F-29），本任务复核并删除残余申报口径；新工具默认风险级 = 组成工具最高风险级；preview 只读由注册表交叉校验兜底（`registry.py:111-142`）。Tests First：沙箱失败→拒绝；单测缺失→拒绝；生成工具触碰 L-X→拦截。Feature Flag：`RSI_LD_ENABLED`（默认关，白名单租户 sim 先行）。Rollback：注册的复合工具可 disable（§41 六操作）。

## §6 组 3C4 · Routing / Cost / Latency Optimizer

| ID | 内容 | 预估 |
|---|---|---|
| 3C4-1 | bandit 推广到剧本阈值（1 剧本 1 参数起步，ε-greedy+EWMA 复用；作为 L-A Job 的在线态） | 3d |
| 3C4-2 | Model Router Optimizer：离线搜索路由权重（历史 fact_model_calls 回放评估），candidate 走 gate | 2d |
| 3C4-3 | Cost/Latency Optimizer 并入 Objective（reward penalty 项调参，改动=RewardSpec 变更走 L-X 人审） | 2d |

## §7 组 3C5 · Context / Memory / RAG Optimizer

| ID | 内容 | 预估 |
|---|---|---|
| 3C5-1 | `ContextStrategy` 接线 runner（六值对象断裂的最后一处；`DefaultContextStrategy` 为对照组，策略可配） | 3d |
| 3C5-2 | Context Optimizer 窄通路（预算/排序参数搜索，离线回放评估） | 2d |
| 3C5-3 | Memory/RAG Optimizer 窄通路（检索 k/阈值参数；依赖 3A5-1 retrieval 信号） | 3d |

## §8 组 3C6 · 引擎收口与操作面

| ID | 内容 | 预估 |
|---|---|---|
| 3C6-1 | 注册表收尾：绑最后 1 个 `UNBOUND_TOOLS` handler → 全量 seal → 生产切换影子对比 → 旧表 `agent/runtime/tools.py` 标记 Deprecated（代码完成；真实切流/两周 shadow 待验） | 2d |
| 3C6-2 | Runner 完整统一「最后一公里」：Run 模型解耦 + effect_signals 声明（SessionDiscipline F-19 已铺地基）；saga ledger 对 agent 节点补偿演练。**旗标已开无兜底，每改必带 90 天 sim 快照级回归** | 3d |
| 3C6-3 | **转-5：L-X 拦截从自申报加固为存储层强制隔离**（PostgreSQL CHECK/trigger + ORM 早失败；受保护资源写路径 DB 层拒绝）+ human_confirmed 留痕复核（代码完成；本地 Docker PostgreSQL 实迁与 raw SQL 负测已通过，生产环境/长期审计待验） | 2d |
| 3C6-4 | 前端 `PlaybooksPage` + `RsiPage`（剧本版本历史与版本 diff / 提案审批队列 / L 级状态 / pacing 真实剩余配额；只读数据源为真实 RSI API） | 4d |

---

## 🪝 后续批次钩子

| 钩子 | 落在 | 不留的代价 |
|---|---|---|
| Candidate 实体含 experiment_id（可空） | 3C0-1 | 3D 实验关联断链 |
| L-D 生成工具的轨迹标记 `generated_by=rsi` | 3C3-1 | 3E 蒸馏数据无法排除自生成工具轨迹 |
| bandit 决策落 fact（arm/reward/更新） | 3C4-1 | 3F contextual bandit 无训练数据 |
| agent 节点的图执行事件带版本四元组 | 3C6-2 | 图内 agent 行为无法进轨迹血缘 |

## 排期与依赖

```
周1    开工检查（背离监控在线断言）· 3C0-1..2
周2    3C1-1..2 · 3C6-1（含影子起）
周3    3C2-1..3
周4    3C3-1 · 3C4-1
周5    3C4-2..3 · 3C5-1
周6    3C5-2..3 · 3C6-2..3
周7    3C6-4 · 验收
```

## 出口验收（全绿才进 3D）

| # | 验收项 | 怎么验 |
|---|---|---|
| 1 | optimizer creates candidate→candidate evaluated 两步通 | 一个 Job 全状态机走完，EvalRun 关联 candidate_id |
| 2 | L-A/B/C/D 各 ≥1 例经 gate 且 **shadow/prod 验证有效**（通路 F-12..29 已建，验证例是本批次交付） | Registry 各一条 gate 通过记录 + shadow 对照；L-C/L-D 含人审记录 |
| 3 | 绕过 gate 的 apply 被拦截 | 拦截测试 |
| 4 | 注册表封口且生产切换 | `assembly.py` seal 生效；旧表调用 grep → 仅 Deprecated 标记处 |
| 5 | 图×agent 双向嵌套 | agent 作图节点跑通一条含 Saga 的流程（测试） |
| 6 | SEO domain 接入 optimizer 0 行引擎改动 | CI 判据仍绿 |
| 7 | ADR-12 定稿 | 状态=已定案 |

## 风险

| 风险 | 缓解 |
|---|---|
| 🔴 L-D 生成工具引入资损/越权 | 沙箱+单测+gate+人审四闸不减；flag 默认关、sim 白名单先行；风险级继承 |
| 🔴 注册表切换中断生产 agent | 双写影子两周 + 切流前仿真器全场景对比（二期 A0 同款纪律） |
| 🟠 optimizer 过拟合 held-out 泄漏 | `include_held_out=False` 仅限迭代、终局强制全量（已有）；Dataset Leakage Test 提前到本批次跑 |
| 🟠 提案洪水（LLM 生成廉价） | pacing 周配额已含；Job 级候选数上限 + 人审队列长度熔断 |

## 明确不做（顺延）

Bayesian/Evolutionary/Population-based 实现（接口留位，Planned）；L-E 训练（3E）；无人审的 L-C+ 自动 apply（永不，L-X 纪律）；通用参数搜索框架（窄通路优先）。

🔴 契约表达不了的，记录进 ADR 待决项，不改契约。
