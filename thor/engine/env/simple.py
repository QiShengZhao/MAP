"""Environment SDK 的最小通用实现（docs/phase2/plan.md §2.3）。

``contracts.Environment``/``VirtualClock`` 协议已经定义好接口；这里给出
唯一的通用参考实现——纯内存虚拟时钟 + 事件日志 + 可观测状态字典。

**这不是店铺仿真器**：真正的店铺仿真器需要需求曲线、供应链时延等电商
领域建模，是 domain pack 的活（批次 B-E 做）。这是任何 domain pack 接入
前，用来验证「Environment 协议本身能不能被正确实现」的最小样例，也是
单测里需要一个可控仿真环境时的现成工具。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta


@dataclass
class SimpleClock:
    """纯内存虚拟时钟：不读系统时间，``advance()`` 手动推进——这是仿真器
    能把「7 天见效」压缩成「几秒测试时间」的唯一原因。"""

    _now: datetime

    def now(self) -> datetime:
        return self._now

    def advance(self, seconds: int) -> None:
        if seconds < 0:
            raise ValueError("clock cannot move backwards")
        self._now = self._now + timedelta(seconds=seconds)


@dataclass
class SimpleEnvironment:
    """``contracts.Environment`` 的最小通用实现。

    ``inject()`` 只把事件记进日志，不直接改 ``state``——真正「事件如何
    改变状态」是 domain pack 订阅/处理这份事件日志后自己决定的，本类不替
    任何领域做假设（这正是 ``contracts.Environment`` 协议的设计目的：
    接口不变，实现体内的差异全部下放给 domain pack）。
    """

    seed: int = 0
    scenario: str = ""
    state: dict[str, float] = field(default_factory=dict)
    events: list[dict] = field(default_factory=list)
    replayed_from: str = ""
    _clock: SimpleClock = field(
        default_factory=lambda: SimpleClock(datetime(2026, 1, 1)))

    def reset(self, scenario: str, seed: int) -> None:
        self.scenario = scenario
        self.seed = seed
        self.state = {}
        self.events = []
        self.replayed_from = ""
        self._clock = SimpleClock(datetime(2026, 1, 1))

    def clock(self) -> SimpleClock:
        return self._clock

    def inject(self, event: dict) -> None:
        self.events.append({**event, "_at": self._clock.now().isoformat()})

    def perturb(self, params: dict[str, float]) -> None:
        self.state.update(params)

    def observe(self) -> dict[str, float]:
        return dict(self.state)

    def replay(self, trace_id: str) -> None:
        self.replayed_from = trace_id
