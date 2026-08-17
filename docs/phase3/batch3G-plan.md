# 三期批次 3G · Continuous Intelligence（任务级实施计划）

日期：2026-08-16 · 状态：**预拆解 v1**（开工前按当时实测回填 §0）
周期：**6 周** · 工作量约 **22 人日** · 需约 **0.8 人并行**
上游：`docs/phase3/plan.md` §19.7/§6 · 输入文档 §30/§31/§40 · 3D（实验/晋级）· 3E（训练）· 3F（策略）

> 前置：优化环（3D 末）与训练环（3E 末）双闭环各已人工驱动走通 ≥1 次——**3G 的全部内容是把「人工驱动」换成「触发器驱动」，不新增任何环节**。
> L4/L5 政策（plan P3-D10）：L4 仅 sim + 白名单租户；L5 只做 Policy 表达与拦截测试，保持关闭。

---

## §0 现状（预期基线，开工前实测复核）

| 领域 | 3F 末预期 | 本批次要补 |
|---|---|---|
| 触发器 | TrainingJob.trigger 五态字段已留（3E4-1 钩子）；drift 告警事件在 domain-events（3D4-2 钩子）；在线 eval 触发器契约已定（3B6-3） | 执行器（3G0/3G1） |
| 自动化 | 优化环/训练环全环节存在，均为人工触发 | 3G2 |
| 晋级 | Promotion 含 auto/manual 标记（3D3-1 钩子）；L4 无 Policy 判定器 | 3G3 |
| 限速 | pacing 硬闸生产级（部署间隔 ≥2×observation_window + 周配额） | 3G 全程继承，自动化不豁免 |

## §1 准入判据

| 类 | 判据 | 任务 |
|---|---|---|
| 双闭环已通 | 人工驱动各 ≥1 次（3D/3E 出口） | 开工检查 |
| 门禁完整 | L-X（含 holdout/RewardSpec 新增项）拦截测试全绿 | 开工检查 |

---

## §2 任务

| 组 | ID | 内容 | 预估 |
|---|---|---|---|
| 3G0 Continuous Eval | 3G0-1 | 定时 eval（suite 级 cron）+ drift-triggered eval（订阅 3D4 告警）；结果进回归基线库，回退自动告警 | 3d |
| 3G1 Continuous Training | 3G1-1 | 🔶 五触发器执行（§40：manual/scheduled/threshold/drift/performance-triggered）→ 管线 Data Window→Dataset Build→Quality Gate→Training→Model Eval→Shadow→Canary→Production（每环节复用既有件，仅编排）（ADR-19） | 5d |
| | 3G1-2 | **训练速率绑定环境反馈速率**：同任务两次重训间隔 ≥ 2×该任务 observation_window；周重训配额（pacing 机制扩展到训练） | 2d |
| 3G2 Auto Candidate / Auto Experiment | 3G2-1 | Auto Candidate：drift 告警/失败簇/背离报告 → 自动创建 OptimizationJob（候选数/频率受 pacing 配额） | 3d |
| | 3G2-2 | Auto Experiment：gate 通过的 candidate 自动建实验（sim/shadow 态；prod 实验仍需人批） | 3d |
| 3G3 受控自动晋级 | 3G3-1 | 🔶 L4 Policy 判定器：实验通过 + guardrail 全绿 + pacing 允许 + **范围 ∈ sim/白名单租户** → 自动晋级（auto 标记 + 全程可回放）；范围外一律回人审 | 4d |
| | 3G3-2 | L5 Policy 表达 + 拦截测试（保持关闭：启用开关本身进 L-X——RSI 不得给自己开 L5） | 2d |

**TASK 3G1-1 §47 要点**：Domain Rules——Quality Gate 不过则管线止于 Dataset Build（不产训练任务）；自动重训产物与人工产物走同一 Registry/Eval/实验通道，无特权路径。Failure Cases：触发风暴（drift 抖动连环触发）→ 触发器去重窗口 + pacing 配额兜底。Rollback：`CONTINUOUS_TRAINING_ENABLED` 关闭即停，进行中任务自然完结不中断。

**TASK 3G3-1 §47 要点**：Why——输入文档 §31 L4「Policy Auto Promote」的受控落地。Domain Rules：白名单租户显式授权（商家侧记录）；auto 晋级后首个观测窗口内 guardrail 劣化 → 自动回滚且该 playbook 降回 L3（自动降级单向，升级须人工）。Tests First：范围外自动晋级 100% 拦截；降级单向性。

## 🪝 钩子

| 钩子 | 落在 | 不留的代价 |
|---|---|---|
| 触发器全部落 lineage（TriggerEvent→Job/Experiment 边） | 3G0-3G2 | 五连问答不了「为什么自动重训」 |
| L4 判定器决策留证据链（EvidenceRecord 形态） | 3G3-1 | 自动晋级不可审计 |

## 排期

```
周1   开工检查 · 3G0-1
周2-3 3G1-1..2
周4   3G2-1..2
周5   3G3-1..2
周6   L4 受控闭环演练 · 验收
```

## 出口验收

| # | 验收项 | 怎么验 |
|---|---|---|
| 1 | L4 受控范围一次完整自动循环（提案→eval→实验→晋级）全程可回放 | lineage + 证据链反查，无人工干预记录 |
| 2 | 触发器五态各演练一次 | drift/threshold 用合成注入 |
| 3 | 自动化不豁免 pacing | 配额耗尽时自动任务被拒（测试） |
| 4 | L4 范围外拦截 100%、L5 关闭且开关在 L-X | 拦截测试 |
| 5 | 自动降级单向性 | 演练：劣化→回滚→降 L3→需人工恢复 |
| 6 | ADR-19 定稿 | 状态=已定案 |

## 风险

| 风险 | 缓解 |
|---|---|
| 🔴 自动化放大 Eval 缺陷（背离未检出时自动晋级坏 candidate） | 背离冻结联动 StopCondition（3D0 钩子）：suite 冻结期间其 gate 结论不得用于自动晋级 |
| 🟠 触发风暴耗尽预算 | 去重窗口 + pacing + 预算熔断三层 |
| 🟠 白名单租户体验受损 | 显式授权 + guardrail 首窗自动回滚 + 一键退出白名单 |

## 明确不做

L5 启用（Policy 表达+测试即止）；prod 全量自动晋级（白名单外永远人审）；自动修改触发器阈值（触发器配置进 L-X）。

🔴 契约表达不了的，记录进 ADR 待决项，不改契约。
