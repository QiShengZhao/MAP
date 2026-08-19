# ADR-12：OptimizationJob 统一接口与算法分级落地

- **状态：已定案（代码已实现；外部验收未完成）**（3C0–3C6 代码审查收口，2026-08-19）
- **批次**：3C0-1 / 3C0-2
- **落点**：`backend/app/engine/rsi/optimization_job.py`（契约）、
  `backend/app/engine/rsi/optimization_adapters.py`（L-A/L-B 迁入）、
  `backend/app/domain/optimization_models.py` + 迁移 0124（持久化）、
  `backend/app/infra/optimization_repo.py`（唯一写入通路）

## 背景

输入文档 §16 要求 Self-Optimization 成为正式平台能力：12 个 Optimizer
全部登记在统一接口 `OptimizationJob → OptimizationObjective → SearchSpace
→ Candidate[] → Evaluation → Ranking` 之下。二期已有 L-A（参数级
`apply.py`）/ L-B（文本级 `text_path.py`）两条窄通路，但各自独立、没有
统一的任务抽象；`human_confirmed` 是裸布尔无留痕（结项验收 转-4）。

## 决策

### 1. 契约照落 §16，引擎层不含任何算法

`optimization_job.py` 只提供五个值对象（Objective / SearchSpace /
Candidate / Evaluation / HumanConfirmation）+ 一个生命周期容器
（OptimizationJob）。§17 的算法（Grid/Random/Bandit/LLM-generated…）
一律不进本模块——3C1+ 各 Optimizer 作为 Job 的生产者接入，引擎只钉
「什么是一个合法的优化任务」。

### 2. Candidate 统一实体，不开平行类型

prompt 变体 / 剧本版本 / 工具 / 路由策略共用 `OptimizationCandidate`：
「改的是哪类东西」由内嵌的 `ChangeDescriptor`（`change_gate` 既有类型）
表达——四类改动 → RSI 层级映射已在 F-9 定案且构造期校验，不重复实现。
`experiment_id` 可空字段是 3D 钩子（不留则实验关联断链，
batch3C-plan「后续批次钩子」第一行）；空串构造期拒绝（既不是「无实验」
也不是合法实验号）。

### 3. 状态机：线性五态 + 一条显式例外

    created → searching → evaluated → ranked → closed

例外：**evaluated → closed**。全部 candidate 都 failed 时对零个成功求值
排名是伪造数据（`rank()` 显式拒绝），Job 必须能收尾而不是永远卡死。
这是对 §47 线性状态机唯一的扩展。非法迁移抛 `JobStateError`。
`mark_evaluated` 要求每个 candidate 都已定案（evaluated 或带原因的
failed）——「悬着的候选被静默跳过」不可能发生。

### 4. gate_change() 是唯一 apply 通路

`mark_applied` 只认「approved=True 且 descriptor 与 candidate 匹配」的
`ChangeGateReport`；report 缺失 / 判红 / 批文与候选不符（拿别的改动的
批文顶替）一律抛 `RSIPermissionError`（绕闸是权限违规，与 `guard.py`
同一失败通道）。Job 层自己**不调** `gate_change`：迁入的 L-A/L-B 在
wrapped 函数内部过闸，批文原样传入——不存在第二次过闸，也不存在绕过
第一次的路径。为此 `ApplyResult` 增加 `gate_report` 透传字段
（缺省 None，既有调用方不受影响）。

已知限制：`ChangeGateReport` 是普通 dataclass，进程内可以伪造一份
approved=True 的报告。本 ADR 不试图在类型层阻止伪造（Python 内无真正的
capability 隔离），防线是「合法代码路径里批文只会来自 `gate_change`」+
审查侧 grep 约束；存储层强制隔离归 3C6-3（转-5）。

### 5. Ranking = Score + Reward

排序键 = `evaluation.score + evaluation.reward`（objective.direction
= minimize 时反向），平分按 candidate_id 定序保证确定性。reward 来自
3B3 纯函数（`compute_reward` 的 scalar_value），由调用方传入不重算——
引擎不知道 RewardSpec 的信号从哪拼。failed candidate 不参与 ranking，
但连同失败原因终身可查（不静默丢弃）。

### 6. human_confirmed 审计留痕（转-4）

裸布尔在 Job 层退役：人点确认收敛为 `HumanConfirmation` 值对象，
谁（confirmed_by）/ 何时（confirmed_at，ISO 串显式传入不取 now，与
EvidenceRecord.created_at 同理）/ 什么身份（actor_role）构造期强制非空，
to_dict/from_dict 往返无损（EvidenceRecord 形态）。`mark_applied` 收到
裸布尔直接 `ContractError`。落库：三要素逐列投影
（`human_confirmed_by/at/role`）+ 完整留痕含 gate 批文摘要落
`apply_audit` JSON。adapter 传给 wrapped 函数时降解为布尔
（`confirmation is not None`），wrapped 行为严格不变。

### 7. L-A/L-B 迁入 = 包一层（3C0-2）

`run_threshold_job` / `run_prompt_variant_job` 用完全相同的参数语义调
wrapped 函数各一次：pacing / L-X / 人审 / gate 调用点一个不动。绿闸走
searching→evaluated→ranked→applied→closed；红闸 candidate 记 failed 走
evaluated→closed；限速/L-X/人审缺失异常原样上抛（Job 停在 searching
随异常丢弃，与迁入前调用方处境相同）。行为不变的证明 =
test_engine_rsi_apply.py / test_engine_rsi_text_path.py 原样全绿 +
adapter 测试逐条对齐既有用例。

### 8. 持久化

两表 `optimization_jobs` / `optimization_candidates`（迁移 0124，
down_revision="0113" 实测链头；0125 预留未用），归属 PLATFORM，唯一
写入通路 `optimization_repo.persist_job`（job 按 id、candidate 按
(job_id, candidate_key) 幂等 upsert）。`human_confirmed_at` 存 ISO 串
不存 DateTime（来源是调用方显式声明的确认时刻，可能回填；有损解析不做，
字典序即时间序）。

## 后果

- 3C1+ 各 Optimizer 只需产出 Candidate 进 Job，门禁/留痕/排名免费获得；
  第二 domain（SEO）接入 optimizer 0 行引擎改动的出口验收依赖此。
- 3D 实验平台经 `experiment_id` 关联候选，无 schema 变更。
- L-C（structure_path）/ L-D（code_path）迁入（3C2/3C3）按同一 adapter
  模式包层即可；`sandbox_passed` 参数如何进批文由 3C2/3C3 决定。

## 未决问题（留给审查/后续批次）

> 本 ADR 的契约决策已定案；以下是后续批次的演进问题，不阻塞当前代码交付。

1. Job 级 `searching` 阶段目前不限制 candidate 数量与预算——§16 的
   Cost Optimizer 落地（3C4）时是否要在契约层加 budget 维度？
2. `mark_applied` 允许同一 Job 多个 candidate 先后 apply（渐进 rollout
   场景）；是否应强制「每 Job 至多 apply 一个」留给 3D 的 promotion
   状态机定夺，契约层暂不设限。
3. `evaluated → closed` 例外之外，是否需要显式 `cancelled` 终态（人工
   叫停搜索中的 Job）——3C6 操作面落地时再议，现阶段异常路径足够。
