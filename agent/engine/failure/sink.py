"""FailureSink 契约：下游落地接口的冻结形态。

``fact_failures`` 表本波未建（TASK 3B4-1 任务简报「关键现实约束」——全仓
0 命中，归 3A/D 数据线，尚未落地）。本文件因此只交付接口契约，冻结给 D
线在建表后实现一个真正写库的 sink；``InMemorySink`` 是本包测试专用的
替身，不代表任何生产行为，不做去重/聚合/落库，只原样保存方便断言。

``FailureSink.record`` 定成 ``async``：本仓库里但凡涉及可能的 I/O
（DB/redis/事件总线，见 ``execution/runner.py`` 的 ``emit()``）一律走
async 通路；即使 ``InMemorySink`` 本身不需要 await 任何东西，接口签名
提前定成 async 能让真正的 DB 实现（未来 D 线接 ``fact_failures``）直接
实现这个 Protocol，不需要在冻结之后再改一次签名。
"""
from __future__ import annotations

from typing import Protocol, runtime_checkable

from agent.engine.failure.contracts import FailureSignal


@runtime_checkable
class FailureSink(Protocol):
    """一条 ``FailureSignal`` 的落地目的地。D 线实现应把它写进
    ``fact_failures``（或建表前的任何过渡存储）；``engine/failure`` 包内
    只依赖这个方法签名，不关心具体落地介质——采集/归一化/分类逻辑与
    落库逻辑解耦，落库表结构定案前不阻塞前三者先行接线。
    """

    async def record(self, signal: FailureSignal) -> None:
        ...


class InMemorySink:
    """仅测试用：把信号原样攒进内存列表，不做任何去重/聚合/落库。"""

    def __init__(self) -> None:
        self.signals: list[FailureSignal] = []

    async def record(self, signal: FailureSignal) -> None:
        self.signals.append(signal)
