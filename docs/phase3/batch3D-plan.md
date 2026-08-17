# 三期批次 3D · Experiment Platform（任务级实施计划）

日期：2026-08-17（v1.1，按 F-13..F-30 收口复核修订）· 状态：**预拆解**（开工前按当时实测回填 §0）
周期：**6 周** · 工作量约 **29 人日** · 需约 **1.0 人并行**
上游：`docs/phase3/plan.md` §19.4/§10 · 输入文档 §18/§28/§30/§39 · 二期 plan §2.4.2（Goodhart 三重防护）/§3.2（自治晋级）

> 前置：3C 出口全绿；背离监控在线（prod 实验准入条件）；版本表（3A0-4）与 gate 记录（3B0）就绪。
> **本批次末 = 优化环（plan §20 第一环）整环验收点。**

---

## §0 现状（实测，2026-08-16 基线）

| 领域 | 现状 | 要补的缺口 |
|---|---|---|
| 实验框架 | 零：无 experiment/variant/assignment 表，无分流服务；归因三方法仅 `contracts.py:31` Literal 枚举 | 3D0 |
| holdout | `eval/held_out.py` 是「eval case 对 RSI 不可见」，**不是流量 holdout** | 3D1 |
| shadow | `execution/shadow_eval.py` 仅日志、flag 默认关 | 3D2 |
| canary / A/B / MAB | 仅 `levels.py:39` `ROLLOUT_STAGES` 字符串常量，无执行器 | 3D2 |
| promotion / rollback | 无执行器；§41 六操作无实现载体 | 3D3 |
| drift | 零（grep drift → 0）；Doris 日窗口数据 3A 起可用 | 3D4 |
| guardrail | 判定层生产级（`guard_metrics.py`）+ **回滚执行器已建（F-24，degrade→rollback 环已闭）**——本批次只做实验联动，不再建执行器 | 3D1 复用 |

## §1 准入判据

| 类 | 判据 | 任务 |
|---|---|---|
| 闭环收口 | 优化环最后两步（experiment validates→production promoted）只差本批次 | 3D0–3D3 |
| Goodhart 防护欠账 | 二期承诺的「永久 holdout」至今无实现 | 3D1-1 |
| prod 准入 | 背离监控在线 + 实验只认 prod 样本用于放权（二期红线） | 开工检查 |

---

## §2 组 3D0 · Experiment Service

| ID | 内容 | 预估 |
|---|---|---|
| 3D0-1 | 🔶 五表 + 服务（Experiment/Variant/Assignment/GuardrailMetric/StopCondition；结构照输入文档 §18：Control/Variant/Cohort/Traffic Policy/Metric/Guardrail/Stop/Result）；Experiment Service 为唯一 Authority；登记 db_bindings→PLATFORM（ADR-13） | 4d |
| 3D0-2 | Experiment Assignment Test（确定性哈希分流/均衡性/同单元一致性） | 1d |

**TASK 3D0-1 §47 要点**：Domain Rules——Metric/GuardrailMetric 一律按 **Metric Registry（3I0）指标名引用**，不得自带口径 SQL（口径唯一，plan §6.5；故 3I0 先于本批次开工）；分流单元默认 tenant×playbook，**域可声明单元类型**（DomainPack 契约新增可选字段 `experiment_unit`，SEO=站点级；引擎不写死单元语义——0 行引擎改动判据的延伸）；`env` 必填，sim/prod 实验物理分列；实验结论用于放权时只认 prod 样本。Tests First：assignment 幂等（同单元同实验恒同臂）；跨租户单元不可混入同 cohort。Failure Cases：实验引用不存在的 candidate → 构造期拒绝；分流器对未知单元类型 fail-loud。

## §3 组 3D1 · 永久 holdout 与 Guardrail 自动停

| ID | 内容 | 预估 |
|---|---|---|
| 3D1-1 | 🔶 **永久 holdout**：RSI/实验永不可触碰对照组（比例可配，默认 10% 单元），周期长于一切 observation_window；holdout 成员表 + 一切 apply/实验路径的排除断言 | 2d |
| 3D1-2 | Guardrail 自动停：GuardrailMetric 劣化超阈 → 实验自动 stop + candidate 回滚（判定复用 `guard_metrics.py`，回滚复用 F-24 执行器，本任务只做 Experiment Service 联动） | 1d |

**TASK 3D1-1 §47 要点**：Why——Goodhart 防护第 2 条（发现「短期赢长期输」的唯一手段）。Domain Rules：holdout 集合**进 L-X 受保护资源**（RSI 不得修改 holdout 划分）；结算器对 holdout 单元照常结算（`baseline_source=holdout`，升级 3A 的 history 基线）。Tests First：apply 路径触碰 holdout 单元被拦截（100% 拦截率，同 L-X 标准）。

## §4 组 3D2 · Shadow / Canary / A-B / MAB 执行器

| ID | 内容 | 预估 |
|---|---|---|
| 3D2-1 | Shadow 落表：影子决策与 prod 决策对照统计（升级 `shadow_eval.py` 日志形态；「如果听我的会怎样」可视化数据源） | 2d |
| 3D2-2 | Canary / Progressive rollout 状态机（sim→prod_shadow→canary→full；每级晋级条件 = gate + 实验结果 + pacing） | 3d |
| 3D2-3 | A/B 分析（显著性检验 + guardrail 联动 + 报告落 Registry）；MAB 模式（bandit 分流态，复用 3C4-1 机制） | 3d |

约定：晋级不得跳级（二期红线，状态机硬编码顺序）；canary 比例与时长按 pacing 联动（部署间隔 ≥ 2×observation_window）。

## §5 组 3D3 · Promotion / Rollback 执行器

| ID | 内容 | 预估 |
|---|---|---|
| 3D3-1 | Promotion：实验通过 → 自动提名 → 按 L 级决定人审 → 版本切换（写版本表 + lineage：Deployment→Experiment→Candidate） | 2d |
| 3D3-2 | Rollback / pin / freeze / disable / replay / reproduce 六操作（§41）：任意版本一键回退；回滚事件进 domain-events | 1d |

## §6 组 3D4 · Drift Detection

| ID | 内容 | 预估 |
|---|---|---|
| 3D4-1 | 九类检测器（§39：Input/Task/Outcome/Reward/Model/Tool/Retrieval/Cost/Latency）；PSI/KS 于 Doris 日窗口计算，检测配置版本化 | 4d |
| 3D4-2 | 响应链 Detect→Alert→Eval→Candidate/Retrain：drift 告警自动触发对应 suite 的 EvalRun，结论建议进 optimizer 输入（Retrain 触发器接 3G） | 2d |

---

## 🪝 后续批次钩子

| 钩子 | 落在 | 不留的代价 |
|---|---|---|
| StopCondition 含 `divergence_frozen`（背离冻结即停） | 3D0-1 | eval 信度失效时实验带病运行 |
| drift 告警事件进 domain-events | 3D4-2 | 3G drift-triggered 训练无订阅源 |
| fact_experiments 接入（3A 空表启用） | 3D0-1 | 实验分析无 OLAP 面 |
| Promotion 记录含 auto/manual 标记 | 3D3-1 | 3G L4 自动晋级无审计区分 |

## 排期与依赖

```
周1    开工检查 · 3D0-1..2
周2    3D1-1..2
周3    3D2-1..2
周4    3D2-3 · 3D3-1..2
周5    3D4-1..2
周6    优化环整环验收（见出口）· 缓冲
```

## 出口验收（全绿才进 3G；**本批次末 = 优化环 DoD**）

| # | 验收项 | 怎么验 |
|---|---|---|
| 1 | experiment validates→production promoted 两步通 | 一个 candidate 经实验晋级，版本表 + lineage 留痕 |
| 2 | **优化环整环 ≥1 次（prod，candidate 可为 L-A/L-B 级）** | executes→trajectory→outcome→doris→eval→reward→failure→candidate→evaluated→experiment→promoted 全链 lineage 反查，五连问可答 |
| 3 | 永久 holdout 拦截率 100% | 拦截测试 + 触碰演练 |
| 4 | guardrail 自动停演练 | 注入劣化指标 → 实验自动 stop + 回滚提名 |
| 5 | 晋级/回滚全程可回放 | 六操作测试 |
| 6 | drift 九类检测器在线 | 各类一条合成 drift 触发告警 |
| 7 | ADR-13 定稿 | 状态=已定案 |

## 风险

| 风险 | 缓解 |
|---|---|
| 🔴 prod 决策量不足以撑显著性 | sim 实验先行验证机制；prod 用 MAB 降样本需求；验收允许 L-A/L-B 小改动 |
| 🟠 分流单元污染（SEO 互链） | 域声明单元类型（3D0-1）；污染检出进 confounded 规则库 |
| 🟠 自动停误杀（指标噪声） | 劣化需连续 N 窗口确认；停后人工复核通道 |

## 明确不做（顺延）

switchback/synthetic_control 归因实现（枚举与接口留位，按域需求后置）；多层重叠实验（量级不需要）；自动实验创建（3G）。

🔴 契约表达不了的，记录进 ADR 待决项，不改契约。
