"""守护指标消费点（批次F wave-7 任务R 子任务2）。

``engine/rsi/guard_metrics.py::evaluate_guard_metrics`` 是纯函数，形状和
不变量早就钉死了（F-2），但在本任务之前没有任何生产调用方——本模块补上
"谁来调它、判定结果去哪儿"这道接线。

**不接定时器**：谁按什么周期调用 ``check_guard_metrics``（cron/celery
beat/事件驱动/domain 侧在每次自改进部署后主动调一次）是 prod 部署侧的
事，不是本模块的职责，本波只交付一个可被外部调度器/消费者直接调用的
函数 + 测试。

**告警通道选择**：复用 ``app.platform_services.burn_monitor.BurnRateMonitor
.alert`` 已经在用的机制——``log.warning`` + ``redis_client.publish`` 到一个
专用频道，不新建通知系统（没有邮件/IM/PagerDuty 等接入，也不该在这里加）。
之所以不借用 ``Runner.emit``/``RunEvent`` 那条通道：guard_metrics 判定的
回滚跟某一次特定 Run 的执行过程无关（它评估的是一次 playbook/自改进部署
前后的指标对比），``Runner.emit`` 假设有 run_id + tenant_session 语境，
这里没有；``redis_client.publish`` 是唯一一个不预设"必须绑在一个 Run
上"的现成告警通道。

**配置来源**：``default_guard_metrics()`` 从本模块内的常量读一组默认阈值
组合作为兜底——它的存在只是为了避免"没有 domain 配置时全平台自改进部署
一条守护指标都没有"这种更糟的状态。真正的 domain 侧配置（不同
playbook/tenant 该盯哪些信号、能容忍多大劣化）如何进来是 prod 接线的事：
最自然的路子是 playbook 定义或 tenant policy 里挂一段
``guard_metrics``声明，调用方在拿到 domain 配置后应该直接构造
``GuardMetric`` 序列传给 ``check_guard_metrics(metrics=...)``，而不是依赖
这里的默认值——``metrics=None`` 只是"没有更好选择时的托底"，不是推荐用法。
"""
from __future__ import annotations

import json
import logging
from typing import Mapping, Sequence

from agent.engine.rsi.guard_metrics import (GuardMetric, GuardVerdict,
                                           evaluate_guard_metrics)
from map_platform.redis_client import redis_client

log = logging.getLogger("guard-metrics-hook")

# redis pub/sub 频道：同 burn_monitor.py 的 "budget:alerts" 是同一类现成
# 机制的复用，不是新造的通知系统。
GUARD_METRIC_ALERT_CHANNEL = "engine:guard_metrics:alerts"

# 默认兜底守护指标集合的劣化容忍度——0.02 是"2 个百分点"这个量级的中性
# 起始值（信号多为 0~1 的比率：转化率/复购率/退款率），不是任何具体
# domain 的产品决策；一旦 domain 侧接入真实配置，这个默认值应该被
# 显式传入的 ``metrics`` 完全覆盖，不会再生效。
_DEFAULT_MAX_DEGRADATION = 0.02


def default_guard_metrics() -> tuple[GuardMetric, ...]:
    """没有 domain 侧显式配置时的兜底守护指标集合。

    只声明两条最通用、几乎所有经营场景都适用的护栏信号（转化率不能降、
    退款率不能升），刻意不覆盖更细分的领域信号（复购率/NPS 等）——那些
    需要 domain 知识才能判断"该不该守、容忍多大劣化"，编个默认值出来
    反而是假装有配置。调用方有更具体的 domain 配置时应该完全绕开这个
    函数，直接构造自己的 ``GuardMetric`` 序列。
    """
    return (
        GuardMetric(signal="conversion_rate", healthy_direction="up",
                   max_degradation=_DEFAULT_MAX_DEGRADATION),
        GuardMetric(signal="refund_rate", healthy_direction="down",
                   max_degradation=_DEFAULT_MAX_DEGRADATION),
    )


async def check_guard_metrics(*, metrics: Sequence[GuardMetric] | None = None,
                              baseline: Mapping[str, float],
                              current: Mapping[str, float],
                              playbook_id: str, env: str) -> GuardVerdict:
    """守护指标消费点：评估 + （必要时）告警的组合入口。

    ``metrics`` 为 ``None`` 时退到 ``default_guard_metrics()``；显式传入
    时完全按传入的走（domain 侧配置应该走这条路）。``evaluate_guard_metrics``
    本身缺数据/空指标集会直接抛 ``ContractError``——本函数不吞掉这个异常
    （同 guard_metrics.py 的"缺数据 fail loud"哲学，一个取不到值就悄悄放行
    的守护指标比没有守护指标更危险）。

    判定结果 ``verdict.must_roll_back`` 为 True 时发一条告警（见模块顶部
    的通道选择），但**不执行任何回滚动作**——回滚目标是
    ``ApplyResult.old_playbook``，真正把状态摁回去是 domain/结算侧的事
    （见 ``guard_metrics.py`` 模块 docstring），这里只负责"把红线亮出来"。

    ``playbook_id``/``env`` 只用来标注告警 payload 里"是谁的哪次部署触发
    的"，不参与判定逻辑本身（判定只看 metrics/baseline/current）。
    """
    resolved = tuple(metrics) if metrics is not None else default_guard_metrics()
    verdict = evaluate_guard_metrics(resolved, baseline=baseline, current=current)
    if verdict.must_roll_back:
        await _alert(verdict, playbook_id=playbook_id, env=env)
    return verdict


async def _alert(verdict: GuardVerdict, *, playbook_id: str, env: str) -> None:
    breaches = [
        {"signal": b.signal, "baseline": b.baseline, "current": b.current,
         "degradation": b.degradation, "allowed": b.allowed}
        for b in verdict.breaches
    ]
    payload = {"playbook_id": playbook_id, "env": env,
              "checked": verdict.checked, "breaches": breaches}
    log.warning("GUARD METRIC BREACH playbook=%s env=%s signals=%s",
               playbook_id, env, [b["signal"] for b in breaches])
    await redis_client.publish(GUARD_METRIC_ALERT_CHANNEL,
                               json.dumps(payload, ensure_ascii=False))
