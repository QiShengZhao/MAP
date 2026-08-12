"""LoopStrategy 接口（docs/phase2/plan.md §2.1）：循环范式可插拔。

现状：``execution/runner.py`` 只有一种循环范式（tool-calling 直到无
tool_calls 或 max_turns），范式选择硬编码，无法按任务类型切换、无法被
Eval Harness B 层对比打分。这里先把「循环范式是一个可互换的策略对象」
在类型层面立住——``LoopStrategy.run()`` 的具体实现（真正调度 model_router
+ Context Assembly + 工具执行）是 Loop Engine 接线到 runner.py 的工作，
批次F 做；本模块不猜那份实现，只固定接口与四种范式的标识。
"""
from __future__ import annotations

from enum import Enum
from typing import Any, Protocol, runtime_checkable


class LoopParadigm(str, Enum):
    REACT = "react"                # 现有 runner.py 的范式：想一步、做一步
    PLAN_EXECUTE = "plan_execute"  # 先出完整计划，再逐步执行
    REFLEXION = "reflexion"        # 执行后自我批判，据此重试
    DEBATE = "debate"              # 多路生成 + 投票/仲裁


@runtime_checkable
class LoopStrategy(Protocol):
    """批次F 接线时的目标接口。当前只是类型契约，无运行时实现。"""

    paradigm: LoopParadigm

    async def run(self, *, context, tools, budget) -> Any: ...
