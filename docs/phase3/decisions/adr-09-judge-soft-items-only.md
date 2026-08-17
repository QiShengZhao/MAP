# ADR-09 · LLM Judge 输出只进软项，三硬项与 Judge 解耦

状态：**已定案**（2026-08-17）· 批次：3B（3B1-1/2/3）· 出口验收 #4/#7 对应项

## 决策

LLM Judge / Pairwise Judge 的任何输出**只能进入 `Score` 的软项**（self_consistency /
action_efficiency / historical_agreement），永远不能产出或覆盖三硬项
（compliance / approval_correct / attribution_valid）。`Score.gate()` 仍是唯一门禁
判定函数，Judge 不构成第二条判定路径。

## 理由

硬项是可机械核验的事实（策略核对、信号归因），软项是模型判断。让 LLM 的判断
渗入硬项，等于把「门禁」降格为「另一个模型的意见」——评测层的静默失效模式。

## 实现与强制方式（不是约定，是类型层）

- `engine/eval/judge.py`：`JudgeScore` 字段集**无法表达**三硬项；回写 `Score` 的唯一
  通路 `merge_soft_score` 把映射目标硬性限制在软项字段集合内，越界构造期
  `ContractError`；`JudgeRubric` 拒绝与硬项字段重名的维度名。
- 自评守卫：`ModelIdentity(model, version)` 两字段，judge 与被评对象同 model+version
  构造期抛错。
- Pairwise 位置偏差对消：双向各判一次，不一致显式输出 `inconsistent`。
- 换 judge 模型/rubric = 新 `EvalRegistryEvaluator` 版本行（`create_evaluator_version`
  append-only，物理强制升版，基线随之重算）。
- 成本：judge 调用经 `runtime/judge_adapter.py` 走 model_router，token 落
  `UsageRecord.detail.purpose="judge"` 可单列监控；`EVAL_LLM_JUDGE_SUITES` 旗标
  默认空 = 不调 judge（prod 默认关惯例）。

锚点：commits ebefc6c / 946d641 / f52168c；测试
`test_engine_eval_judge.py`（含极端值下硬项逐位不变断言）、`test_judge_adapter.py`。

## 待决项

- Judge rubric 变更目前走 EvaluatorVersion 升版但**无人审**——是否将 rubric 纳入
  L-X 受保护资源，留 3C/3H 治理复核定夺。
