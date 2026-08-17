"""LoopStrategy 接口（docs/phase2/plan.md §2.1）：循环范式可插拔。

现状（二期收口第一波已接线）：四种范式全部有真实实现——REACT 是
``execution/runner.py::Runner._agent_loop`` 里原有的硬编码循环（想一步、
做一步），PLAN_EXECUTE/REFLEXION/DEBATE 分别是 ``plan_execute.py``/
``reflexion.py``/``debate.py`` 里的真实实现，均有独立测试（见
``tests/test_engine_loop_strategies.py``）。``execution/runner.py`` 已经
按 per-run 配置字段 ``run.agent_config["paradigm"]`` 做选路（见
``Runner._resolve_paradigm``/``Runner._agent_loop_via_strategy``）：缺省
或配置成 ``"react"`` 时走原有硬编码循环，逐字节不变；配置成其它合法值
时委托给对应 Strategy 真实驱动，模型调用/工具执行仍复用生产的
``ModelRouter``/``self._execute_tool``。本模块只固定 Protocol 契约与四种
范式的标识，不重复实现选路细节（选路细节的诚实范围边界见
``Runner._agent_loop_via_strategy`` 文档字符串）。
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
    """LoopStrategy 契约：``paradigm`` 标识 + 统一的 ``run()`` 签名。四个
    具体实现见 react.py/plan_execute.py/reflexion.py/debate.py；
    ``execution/runner.py::Runner._agent_loop_via_strategy`` 是它们在生产
    环境的选路调用点（REACT 除外——它是 runner.py 自己的硬编码循环，不
    经这张选路表）。"""

    paradigm: LoopParadigm

    async def run(self, *, context, tools, budget) -> Any: ...
