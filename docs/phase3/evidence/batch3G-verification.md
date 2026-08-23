# Batch 3G 出口审计证据

验证日期：2026-08-24（Asia/Shanghai）
范围：3G0 Continuous Eval 的真实 EvalRegistry adapter；不修改
`batch3G-plan.md` 状态，不把本地 fake/SQLite 证据外推为生产自动闭环。

## 3G0 定向验证

```text
cd /Users/feifei/MAP/backend
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_continuous_eval_registry.py
```

结果：**7 passed，2 warnings**。

覆盖内容：

- suite key/version、tenant、case membership 和 adapter tenant binding；
- scheduled service → compare/record 的真实接线；
- baseline insufficient/no-regression 语义和回归比较；
- runner `passed` 与 Registry gate 的分离，分数不能伪造 gate；硬失败即使高分也不能写 `gate_passed=True`；
- `EvaluationOutput` 没有 compliance 语义时保守写 `compliance=False`，并保留 `runner_passed` evidence；
- run-key 幂等、payload 冲突 fail-closed；
- A/B/A environment/config 交替不会重复创建 evaluator 版本；
- evaluator/run/result 通过现有 `app.infra.eval_registry_repo` 落库；
- nested transaction 失败无部分 evaluator/run/result 写入。

## 3G 组合回归

```text
../.venv-test/bin/python -m pytest -o addopts='' --no-cov -q \
  tests/test_continuous_eval.py tests/test_continuous_eval_registry.py \
  tests/test_continuous_training.py tests/test_continuous_automation.py \
  tests/test_continuous_promotion.py
```

结果：**82 passed，2 warnings，30.44s**。warning 为既有依赖弃用提示和
既有测试的 `pytest.mark.asyncio` 非 async 提示。

## 任务与出口判定

| 范围 | 状态 | 证据 | 尚缺证据 |
|---|---|---|---|
| 3G0-1 EvalRegistry adapter | **PARTIAL** | 现有 EvalRegistry ORM/repository 的隔离 SQLite 写入、读回、幂等、scope/case/事务负例通过 | 真实 suite cron、3D drift 订阅、生产运行记录和自动告警传输 |
| 3G1 Continuous Training | **PARTIAL** | 本次组合回归覆盖既有编排契约 | 本任务未改变训练状态机；无真实五触发器执行和生产训练闭环 |
| 3G2 Auto Candidate/Experiment | **NOT RUN** | 不在本次 adapter 范围 | 无真实自动 candidate/experiment 记录 |
| 3G3 Controlled Auto Promotion | **NOT RUN** | 不在本次 adapter 范围 | 无 L4 sim 白名单完整循环、生产晋级或自动回滚演练 |

## ADR / operational boundary

`docs/phase3/adr/ADR-19-continuous-eval-registry-boundary.md` 为 Accepted，
仅确认已决的 authority、scope、幂等和事务边界。真实 scheduler/drift
subscription、生产 EvalRegistry 运行、L4 自动闭环和 L5 启用仍为 **PARTIAL**
或 **NOT RUN**，不得用本地 SQLite/单测冒充生产出口。
