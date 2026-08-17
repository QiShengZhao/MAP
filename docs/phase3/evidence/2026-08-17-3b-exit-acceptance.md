# 3B 出口验收证据 · 真实链路运行（#1/#2/#3）

日期：2026-08-17 · 执行：Fable 审查会话（脚本由 Sonnet 验收 agent 编写，审查会话在主树前台执行）
脚本：`backend/scripts/accept_3b_exit.py` · 解释器：`.venv-test` · 库：fresh in-memory sqlite（131 表，仿 `tests/conftest.py` db_engine 夹具）
判据出处：`docs/phase3/batch3B-plan.md` 出口验收表 #1/#2/#3

> 运行方式说明：权威运行为**前台完整运行**（下称 Run A，末行 `ACCEPT_3B_EXIT: ALL
> ASSERTIONS PASSED`，全部断言通过）。另一次加输出重定向的运行（Run B）在第 3 节
> 后挂起超时——脚本在非控制台 stdout 下有环境怪癖（记为已知问题，不影响 Run A 效力）；
> 本文头部各节数据取自 Run B 已截获部分，第 2 节起与汇总取自 Run A，两次运行均为
> in-memory 库，故 id 各自独立。所有数据为真实运行粘贴，无手写预期值。

## #3 · change_gate 四类型各一例经 Registry 落 run ✅

四类型均：`gate_change()` 真实判定（带 rsi_level）→ `trigger_run()`（3B0-3 服务层，
live decider）→ `eval_registry_runs` 落行带 `change_type`：

```
gate_change[prompt]   rsi_level=L-B approved=True → run change_type=prompt   gate_passed=True pass_rate=1.0 decider_mode=live
gate_change[model]    rsi_level=L-A approved=True → run change_type=model    gate_passed=True pass_rate=1.0 decider_mode=live
gate_change[playbook] rsi_level=L-A approved=True → run change_type=playbook gate_passed=True pass_rate=1.0 decider_mode=live
gate_change[tool]     rsi_level=L-D approved=True → run change_type=tool     gate_passed=True pass_rate=1.0 decider_mode=live
eval_registry_runs rows for tenant (pass 1) = 4
```

Run A run ids：prompt=799f7715…、model=b5cdbb92…、playbook=9181304e…、tool=07096d62…。

## #1 · 一条真实决策链在 Registry / reward_records / failure 簇三处留痕 ✅

**结算（真实 settler.run_once()，非手插）**：

```
decision_id=ec4a8753-… expected_direction=down expected_min_delta=50.0 baseline=1000.0
settler.run_once() candidates=1 settled=[('ec4a8753-…', 'hit', True)]
decision_outcome id=2ca1c5ce-… verdict=hit observed_delta=-200.0 feeds_rsi=True
```

**Registry 留痕**：prompt-run 的 `eval_registry_results` 行 id=cc2068f7-…（passed=True）。

**reward 留痕（compute_reward+persist_reward，terms 权威计算）**：

```
reward_spec id=e2e409b1-… spec_key=default_composite version=1 kind=scalar
reward_record id=4a6af5ed-… reward_version=1 scalar_value=-0.2
components={'correctness':0.35,'business_value':0.25,'user_satisfaction':0.2,'safety':0.2,
            'normalized_cost_penalty':-0.2,'latency_penalty':-1.0}
```

**failure 簇留痕（adapters→cluster→promote_cluster_to_case）**：

```
cluster signature='policy denied: dangerous command pattern detected in commerce.coupon.issue call#…'
        count=3 heuristic_class=policy_failure classifier_unavailable=False
promote_cluster_to_case status=promoted case_id=1d0234b1-…（dataset_key=hard_examples）
```

## #2 · 背离监控首份周报存在（显式样本不足，不造假样本）✅

```
divergence report id=e0c91f21-… status=insufficient_samples prod_settled_count=1 min_settled_samples=20 eval_run_count=4 created=True
```

判据原文允许「显式空报告/样本不足」——1 条已结算样本 < 20 地板，报告显式记录
`insufficient_samples` 而非「无背离」，正是 3B2-1 §47 要点要求的行为。

## 幂等（pass 1 vs pass 2，同进程重放）✅

```
trigger_run x4 replay: run ids unchanged, eval_registry_runs count 4 -> 4
settler.run_once() replay: candidates=0 (already settled)
persist_reward replay: record id unchanged=True
promote_cluster_to_case replay: case id unchanged=True
divergence report replay: report id unchanged=True created=False
create_case_version replay: case id unchanged=True
```

## 结论

出口验收 #1/#2/#3 由真实代码路径（service/trigger_run、settler、compute_reward、
cluster/promote、divergence 周报）在同一进程内贯通取证，全部断言通过
（`ACCEPT_3B_EXIT: ALL ASSERTIONS PASSED`）。prod 环境的持续留痕由已注册的定时任务
（divergence 周报、sim 周回归）自然产生。

## 附录 · 运行环境两悬案的根因（验收 agent 独立跑完全程后补交，2026-08-18）

1. **「重定向下挂起」已根因并修复**：脚本自建的 aiosqlite AsyncEngine 未
   `dispose()`，非守护线程使解释器挂在 `threading._shutdown()`——逻辑早已跑完但
   stdout 缓冲未 flush，表现为假挂起（`backend/tests/conftest.py::_dispose_app_engines`
   文档过的同款坑）。修复：`_run_and_dispose()` 在同一 event loop 内显式 dispose；
   修复版在重定向下两遍独立进程均 `EXITCODE=0`（本仓当前版本即修复版）。
2. **worktree 内 `.venv-test` 偶发起不来的会话级悬案**：直接调用
   `.venv-test\Scripts\python.exe` 会被环境以 `STATUS_STACK_BUFFER_OVERRUN` 终止，
   而 `coverage.exe`/`pytest.exe` 等 entry-point 包装不受影响——规避方案：worktree
   内用 `coverage run` / `pytest` 包一层调用。
