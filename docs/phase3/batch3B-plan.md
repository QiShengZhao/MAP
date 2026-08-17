# 三期批次 3B · Evaluation Intelligence（任务级实施计划）

日期：2026-08-17（v1.3，波次进度回填）· 状态：**进行中**（Fable 审查 / Sonnet 开发）

> **已合入 main（2026-08-17，均经审查+主树复验）**：3B0-1（b3cc887）· 3B0-2（1fcb6bf+5b5b9a4+ceaae0d，api.py 委托切换 7123086，白名单燃尽 EvalCaseRecord）· 3B0-3（18d775a，**H5 已冻结** 87e9884）· 3B1-1/2（ebefc6c+946d641）· 3B2-2（f52471c，三态回退判定）· 3B3-1（91a4385，出口验收 #6 落地）· 3B4-1（2a86a5d）· 3B6-0（fe7668f，前置小任务）。
> **第二波已合入（2026-08-17 晚）**：3B2-1（f4edfbc，🔶背离监控在线——四态判定/20 样本地板/diverged→freeze_gate+告警/ISO 周报幂等/注册器定时任务；0138）· 3B4-2（93b69dc，聚类+LLM 归类端口，建议不覆写启发式判定）· 3B3-2（71d3b15，reward 计算纯函数+PG 暂存 reward_records；0139）。
> **第三波已合入（2026-08-17 夜）**：3B3-3（3a025d6，expr↔terms 一致性校验上线即抓出默认模板格式漂移+Process Reward 契约,**H6 已冻结** 68d7162）· 3B4-3（5ff968e，Hard Example 复用 eval_registry_cases 不建表,0140 释放）· 3B5-1（7249581，标注任务 CAS 状态机+EvalResult 联动;0119）。组 3B0/3B3/3B4 全组完成。
> **收尾波已合入（2026-08-17 深夜）**：3B1-3（f52168c）· 3B2-3+3B2-3b（4b82019+85c6c4e，注册表事实全调用点接线，model_path 诚实 TODO）· 3B5-3（15b86b5）· 3B6-1/2/3（sim 逐位复现 F-25、SEO 首次过 C 层、held_out 两处 0.0 处置、触发器契约）。
> **出口验收 7/7 ✅（2026-08-17）**：#1/#2/#3 真实链路证据见 `evidence/2026-08-17-3b-exit-acceptance.md`（af2abf0）;#4/#6 类型层+测试;#5 sim 周任务在线;#7 ADR-09/10 已定案（2844ba2）。**后端侧批次完成**。
> **F 线已完成（2026-08-18 凌晨）**：3B0-4 EvalPage（7424faf——null 三率统一渲染「样本不足」，阈值只读+L-X 提示，SVG 趋势图零新依赖）· 3B5-2 标注工作台（ce5ce76——四态看板/原子领取 409 显式/三类表单，preference 对比借鉴 erp 审批形态不跨 app import）；权威构建 f0a99be（route-smoke console=24）。**批次 3B 全量完成（21/21 + 验收证据）**。
> 遗留台账（均有归属）：3B2-1 无 kill-switch、背离阈值/窗口未 API 化、验收脚本重定向挂起（欠 3H）、model_path registry 接线（TODO 3C）、annotation 过期回收无定时 job（前端有手动按钮，定时化随需求）。F 线其余页面（Playbooks/RsiPage 等 H7、DataCatalogPage 等 H4）契约未冻结，归 3C/3I 波次。

> **开工复核结论（2026-08-17，轨2 规定动作「commerce suite held-out 空集」）**：
> ① 空 held-out 集下 `SuiteReport._pass_rate` 返回 **1.0**（`engine/eval/runner.py:75-76`）——零覆盖显示为满分，
> 与「样本不足要报样本不足」原则相悖；当前 `held_out_pass_rate` 全仓零消费方，**改语义无兼容负担，3B0 持久化
> EvalResult 前必须修**（空集返回 None/not_applicable + 落库带样本数列），否则 Registry 会把真空 1.0 写成历史事实。
> ② `packs/commerce/pricing.py:182` 与 `packs/seo/pack.py:263` 仍显式 `held_out_ratio=0.0`（cart_recovery 已改回
> 缺省 0.2，但唯一 case 哈希落 visible 桶，实际 held-out 仍空）。两处 0.0 的去留并入 3B6-2 处理。
> → 新增前置小任务 **3B6-0**：空集语义修正 + 消费方接入约定，排在 3B0-1 合入前后立即做。
周期：**8 周** · 工作量约 **46 人日** · 需约 **1.2 人并行**
上游：`docs/phase3/plan.md` §19.2/§9.2/§9.3 · 输入文档 §12/§13/§29/§37 · `docs/phase2/engine/eval-harness.md`

> 前置：3A 出口全绿（尤其 `decision.settled` 事件与 feeds_rsi 真实样本——本批次 Business Eval 与背离监控的数据源）。

---

## §0 现状（实测，2026-08-16 基线）

| 领域 | 现状 | 要补的缺口 |
|---|---|---|
| Eval 引擎层 | A/B/C 三层 + change_gate + held-out **引擎级完整**（`engine/eval/`，测试扎实） | 持久化 / API / 前端全无 |
| Eval 持久化 | `eval_cases` 表只写不读（`services/shop_erp/api.py:887` 唯一写入方）；无 suite/run/result/evaluator 表 | EvalRegistry 11 实体（3B0） |
| Judge | LLM Judge / Pairwise Judge 零存量（grep judge/rubric → 0） | 3B1 |
| 背离监控 | 零（grep divergence/背离 → 0）——eval-harness.md §6 承诺「二期完整」的三重防过拟合缺此一环 | 3B2；**3C/3D 准入条件** |
| A/B 层事实 | `approval_correct`/`attribution_valid` 由 Decider 自申报（`eval/runner.py` 文件头自陈），F-1 注册表已可供事实 | 3B2-3 |
| Reward | 零；`Score` 三硬项+三软项是 eval 打分不是 reward | 3B3 |
| Failure | 信号散点（`Run.error`/`tool.blocked`/`critic.blocked`/`RiskIncident`）无聚合；fact_failures 已随 3A 建 | 3B4 |
| Human Feedback | 驳回样本捕获唯一通路（N3）；无标注/评分 | 3B5 |
| 仿真/回放 | ReAct 回放 + commerce 两仿真器 + SEO 仿真器（F-14 已入库）；90 天 sim 无人值守验收**已跑，证据存档**（F-25，`docs/phase2/evidence/`）——欠账已清，剩回归化 | 3B6 |

## §1 准入判据

| 类 | 判据 | 任务 |
|---|---|---|
| 二期承诺未兑现 | 背离监控是「发现 Eval 已经骗人」的唯一手段，缺位则三期一切自动化的准入无效 | 3B2-1 |
| 解锁下游 | 3C optimizer 排序要 Reward；3E Preference 要结算对+驳回样本 | 3B3 / 3B5 |
| 平台化 | 引擎级能力无持久化 = 不可运营、不可回归 | 3B0 |

---

## §2 组 3B0 · EvalRegistry 持久化与操作面

| ID | 内容 | 预估 |
|---|---|---|
| 3B0-1 | 🔶 EvalRegistry 11 实体表（EvalSuite/EvalVersion/EvalDataset/EvalCase/Evaluator/EvaluatorVersion/EvalRun/EvalResult/Evidence/Threshold/Gate 配置）；登记 db_bindings→PLATFORM | 3d |
| 3B0-2 | `eval_cases` 旧表迁入（旧写入路径转 Deprecated，见 plan §3.3） | 2d |
| 3B0-3 | Eval API（suite CRUD / 触发 run / 查结果 / gate 状态） | 3d |
| 3B0-4 | 前端 `EvalPage`（F遗-10 前半；suite 列表 / run 历史 / 分数趋势 / gate 红绿） | 3d |

**TASK 3B0-1 §47 要点**：`Score.gate()` 语义不动——Registry 只存 Threshold 配置，判定仍走 `contracts.Score.gate()`（唯一门禁，不出现第二套）。Tests First：run 结果落库幂等；EvalVersion 升版不改历史 run；gate 阈值变更需 L-X 审批路径（`EVAL_GATE_THRESHOLD` 已在受保护资源）。Failure Cases：suite 引用不存在的 case 版本 → 构造期报错。

## §3 组 3B1 · LLM Judge / Pairwise Judge

| ID | 内容 | 预估 |
|---|---|---|
| 3B1-1 | LLM Judge evaluator（经 model_router；rubric 版本化进 EvaluatorVersion；输出进**软项**，不碰三硬项——门禁语义不变，ADR-09） | 3d |
| 3B1-2 | Pairwise Judge（两 candidate 输出对比裁决；位置偏差对消：双向各判一次） | 2d |
| 3B1-3 | Judge 模型注册与成本核算（judge 调用计入 fact_cost，`purpose=judge` 标记） | 1d |

约定：Judge 按 suite 白名单灰度（`EVAL_LLM_JUDGE_SUITES`）；Judge 与被评模型不得同一 model+version（自评偏差）；Judge 打分方差进 B 层方差门禁。

## §4 组 3B2 · 背离监控 / 回归基线 / 注册表事实

| ID | 内容 | 预估 |
|---|---|---|
| 3B2-1 | 🔶 **Eval-prod 背离监控**：suite 分数 vs prod 结算 verdict 相关性周报（订阅 `decision.settled`）；背离超阈 → 告警 + **冻结该 suite 的 gate 资格**（状态落 Registry） | 3d |
| 3B2-2 | 回归基线库：每次 gate 通过分数入库；Regression Eval = 新分数对基线的显著回退检测 | 2d |
| 3B2-3 | A/B 层接注册表事实（F遗-8）：`approval_correct` 从 PolicyView 推导、`attribution_valid` 从 SignalSpec 推导，Decider 自申报路径删除 | 2d |

**TASK 3B2-1 §47 要点**：Why——三期一切自动化以 Eval 为准入，背离监控是唯一自检；它是 **3C L-C 以上 optimizer 与 3D prod 实验的硬性准入条件**（plan §21 风险表）。Domain Rules：相关窗口 ≥ 20 个已结算样本才出结论，不足则报「样本不足」而非「无背离」（静默做错事预防）。Failure Cases：suite 无 prod 对应决策 → 显式 `not_applicable`。Rollback：冻结可人工解除（留审计）。

## §5 组 3B3 · Reward Platform（窄通路）

| ID | 内容 | 预估 |
|---|---|---|
| 3B3-1 | `RewardSpec`/`RewardVersion` 表 + 首个模板（plan §9.3 公式）；**纳入 L-X 受保护资源**（改 reward=改优化目标，人审）（ADR-10） | 2d |
| 3B3-2 | Reward 计算窄通路：EvalResult + DecisionOutcome → scalar/multi-objective reward → fact_rewards | 2d |
| 3B3-3 | Reward Consistency Test（同 RewardVersion 同输入同输出；改版走人审拦截测试）+ Process Reward 契约定稿（消费在 3F） | 2d |

## §6 组 3B4 · Failure Mining

| ID | 内容 | 预估 |
|---|---|---|
| 3B4-1 | Failure Taxonomy 枚举契约（输入文档 §29 全 13 类）+ 失败信号统一采集进 fact_failures | 1d |
| 3B4-2 | 聚类窄通路：signature（error 归一化 + 版本四元组）分组 + LLM 辅助归类（经 model_router） | 3d |
| 3B4-3 | Hard Example 自动入 Regression Dataset（Dataset Registry 3E 前先落 PG 待迁清单）+ Failure→Candidate 建议链（失败簇作 optimizer 输入格式） | 2d |

## §7 组 3B5 · Human Feedback

| ID | 内容 | 预估 |
|---|---|---|
| 3B5-1 | 标注任务表 + API（任务分发/领取/提交；标注结果进 EvalResult 与 Preference 池） | 2d |
| 3B5-2 | 工作台标注通道（复用审批 UI 形态） | 2d |
| 3B5-3 | 驳回样本自动入 Preference 池（N3 通路升级：rejected 决策 = chosen/rejected 对的 rejected 侧） | 1d |

## §8 组 3B6 · Benchmark 与仿真扩展

| ID | 内容 | 预估 |
|---|---|---|
| 3B6-1 | 90 天 sim 纳入定期回归（以 F-25 报告为基线，回退可检测；不再是补跑） | 1d |
| 3B6-2 | 仿真场景库扩充（危机场景 + SEO 域场景接入 C 层） | 2d |
| 3B6-3 | Latency Eval 软项 + 在线 eval 触发器契约（执行在 3G） | 1d |

---

## 🪝 后续批次钩子

| 钩子 | 落在 | 不留的代价 |
|---|---|---|
| EvalRun 关联 candidate_id（可空） | 3B0-1 | 3C optimizer 排序与 lineage 断链 |
| fact_rewards 含 reward_version 列 | 3B3-2 | 3F RM 训练无法按版本切数据 |
| Preference 池表含 §34 治理字段 | 3B5-3 | 3E 迁 Dataset Registry 返工 |
| 背离监控状态可被 Experiment 订阅 | 3B2-1 | 3D 自动停失去 eval 信度信号 |

## 排期与依赖

```
周1-2  3B0-1..2 · 3B4-1
周3    3B0-3..4 · 3B3-1
周4    3B1-1..3
周5    3B2-1..3（背离监控最先出报告）
周6    3B3-2..3 · 3B4-2
周7    3B4-3 · 3B5-1..3
周8    3B6-1..3 · 验收
```

## 出口验收（全绿才进 3C）

| # | 验收项 | 怎么验 |
|---|---|---|
| 1 | evaluation generated→reward calculated→failure identified 三步通 | 一条真实决策链在 Registry/fact_rewards/failure 簇各留痕 |
| 2 | 背离监控在线 | 首份周报存在（有告警实例或显式空报告/样本不足） |
| 3 | gate 覆盖 prompt/model/playbook/tool 100% | change_gate 四类型各一例过 Registry 落 run |
| 4 | Judge 不碰三硬项 | 测试断言硬项与 Judge 输出解耦 |
| 5 | 90 天 sim 回归在线 | 定期任务存在且首轮对 F-25 基线无回退 |
| 6 | Reward 在 L-X 内 | 改 RewardSpec 无人审被拦截（测试） |
| 7 | ADR-09/10 定稿 | 文件状态=已定案 |

## 风险

| 风险 | 缓解 |
|---|---|
| 🔴 背离监控样本不足（prod 决策量小） | 报「样本不足」不报「无背离」；sim 决策先行验证管道 |
| 🟠 LLM Judge 成本失控 | 白名单灰度 + judge 成本单列监控 + 预算熔断复用 |
| 🟠 Judge 分数漂移污染基线 | EvaluatorVersion 固定；换 judge 模型=新版本+基线重算 |

## 明确不做（顺延）

在线 eval 执行（3G）；Adversarial 场景自动生成（3E Synthetic）；标注众包/多人一致性（按需后置）。

🔴 契约表达不了的，记录进 ADR 待决项，不改契约。
