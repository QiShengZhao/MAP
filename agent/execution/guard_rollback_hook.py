"""守护指标「采样 → 判定 → 回滚」编排（在 F-23 消费点 hook 的基础上补齐）。

F-23（``guard_metrics_hook.py``）把「评估 + 告警」接上了生产可调用的形状，
但它的模块 docstring 写得很明确：判定结果 ``must_roll_back`` 为真时只发
告警，「不执行任何回滚动作」——回滚目标是 ``ApplyResult`` 系列的回滚位，
真正把状态摁回去留给了 domain/结算侧。``engine.rsi.rollback`` 就是那个
「结算侧」的引擎无关实现；本模块把两者接在一起，补上 F-23 刻意留白的
最后一段。

**不接定时器**：与 F-23 同一立场——谁按什么周期调用
``sample_evaluate_and_maybe_rollback``（cron/celery beat/事件驱动/domain
侧在每次自改进部署后主动调一次）是 prod 部署侧的事，不是本模块的职责。
本波只交付一个可被外部调度器/消费者直接调用的编排函数：

    metric_source（采样）→ check_guard_metrics（判定 + 告警，复用 F-23）
    → must_roll_back 时 execute_rollback（真的切回 + 审计记录）

``metric_source`` 是 sim/生产共用的注入点：sim 下传一个返回固定/受控
``(baseline, current)`` 的 async 函数（见 ``tests/`` 里的端到端用法）；
prod 定时器接线时换成真实指标查询（burn_monitor 已经在用的信号源，或
独立的指标服务客户端），本函数不关心它怎么取数，只关心它返回的形状。
"""
from __future__ import annotations

from typing import Awaitable, Callable, Mapping

from agent.engine.rsi.guard_metrics import GuardMetric, GuardVerdict
from agent.engine.rsi.rollback import (ActiveStateStore, AnyApplyResult,
                                     RollbackRecord, execute_rollback)
from agent.execution.guard_metrics_hook import check_guard_metrics

# 一次采样：返回 (baseline, current) 两张信号名->值的映射，形状与
# ``evaluate_guard_metrics``/``check_guard_metrics`` 要求的一致。sim 下
# 直接闭包捕获注入的固定值；prod 接线时换成真实查询（不在本模块范围）。
MetricSource = Callable[[], Awaitable[tuple[Mapping[str, float],
                                            Mapping[str, float]]]]


async def sample_evaluate_and_maybe_rollback(
        *, metric_source: MetricSource,
        apply_result: AnyApplyResult,
        store: ActiveStateStore,
        target_id: str, env: str,
        metrics: tuple[GuardMetric, ...] | None = None,
        ) -> tuple[GuardVerdict, RollbackRecord | None]:
    """采样 → 判定 → （必要时）回滚的一次完整编排，可被定时器/调度器调用。

    ``apply_result`` 是要在破线时回滚到的目标——调用方在部署后持有的那个
    ``ApplyResult``/``TextApplyResult``/``StructureApplyResult``/
    ``ToolCodeApplyResult``（四选一，``execute_rollback`` 自己按类型分派）。

    判定阶段复用 F-23 的 ``check_guard_metrics``：默认兜底指标集合、
    缺数据 fail loud（``ContractError`` 直接冒泡，本函数不吞）、破线时
    经 redis 频道告警一次的行为完全不变。``must_roll_back`` 为真时才调用
    ``engine.rsi.rollback.execute_rollback`` 真的切回状态——这是 F-23
    刻意留白、本模块补上的那一步。``must_roll_back`` 为假时第二个返回值
    是 ``None``（指标健康，没有回滚记录）。
    """
    baseline, current = await metric_source()
    verdict = await check_guard_metrics(
        metrics=metrics, baseline=baseline, current=current,
        playbook_id=target_id, env=env)
    if not verdict.must_roll_back:
        return verdict, None

    record = execute_rollback(verdict, apply_result, env=env,
                              target_id=target_id, store=store)
    return verdict, record
