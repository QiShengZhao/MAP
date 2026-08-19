"""守护指标回滚执行器（plan.md §2.4.2 三重防护第 1 条的最后一段）。

``guard_metrics.py::evaluate_guard_metrics`` 只产出判定（``GuardVerdict``），
四条 apply 窄通路——``apply.py``（L-A）/``text_path.py``（L-B）/
``structure_path.py``（L-C）/``code_path.py``（L-D）——在 ``applied=True``
时各自带一个回滚位，但都刻意「不接线」（各自模块 docstring 原话：
「只产出判定/落地结论，不执行写库」）。截至 F-23，``execution/
guard_metrics_hook.py`` 把「评估 + 告警」接上了，但它自己的 docstring
写得很明确：「判定结果 must_roll_back 为 True 时发一条告警……但不执行任何
回滚动作」——「劣化 → 回滚」这条链路在告警之后就断了。

本模块补上断掉的那一段：把 ``GuardVerdict.must_roll_back`` 真的落成一次
状态切回 + 一条可审计记录。

四个层级的回滚位形状不同，不假装它们同构：

- L-A（``apply.ApplyResult``）/L-C（``structure_path.StructureApplyResult``）
  ——回滚位是完整的 ``Playbook``（旧版剧本本身就是可直接生效的回滚目标）。
- L-B（``text_path.TextApplyResult``）——回滚位是一个 ``int``（父版本号）；
  引擎不持有旧版本的完整文本，只知道「退回哪个版本号」，这是
  ``rollback_to_version`` 字段本身的形状决定的。
- L-D（``code_path.ToolCodeApplyResult``）——回滚位是 ``ToolRollback``，
  restore（切回旧工具实现）与 deregister（注销全新工具，没有旧版本可退）
  二选一，语义不能被硬拗成同一种。

**「当前生效状态」存在哪儿是调用方的事**：本模块不持有、不假设任何具体
存储实现（数据库/redis/内存），只认 ``ActiveStateStore`` 协议——env 隔离
是这个协议的一部分（同一 ``target_id`` 在不同 env 下的生效状态互不干扰，
sim 的回滚不能碰到 prod 的状态，反之亦然）。``InMemoryActiveStateStore``
是进程内实现，供 sim/测试，以及「domain 侧还没有真实部署状态表」的调用方
兜底使用。

**幂等**：同一 target_id 的「当前生效状态」如果已经等于本次回滚要切到的
位置（版本/身份相同），``execute_rollback`` 不会再写一次——重复触发同一
判定（比如告警通道被多次消费、编排层重试）不应该产生第二次「回滚事件」。
``RollbackRecord.already_applied`` 显式标出这一次是不是幂等短路，供调用方
判断要不要再发一次通知。

引擎层、域无关：不 import ``app.packs`` 下任何东西。
"""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Protocol, Union

from agent.engine.contracts import ContractError, Playbook, ToolSpec
from agent.engine.rsi.apply import ApplyResult
from agent.engine.rsi.code_path import ToolCodeApplyResult, ToolRollback
from agent.engine.rsi.guard_metrics import GuardBreach, GuardVerdict
from agent.engine.rsi.structure_path import StructureApplyResult
from agent.engine.rsi.text_path import TextApplyResult

# 四条窄通路的 apply 结果，回滚执行器统一收口的输入形状。
AnyApplyResult = Union[ApplyResult, TextApplyResult, StructureApplyResult,
                       ToolCodeApplyResult]

_LEVEL_BY_TYPE: dict[type, str] = {
    ApplyResult: "L-A",
    TextApplyResult: "L-B",
    StructureApplyResult: "L-C",
    ToolCodeApplyResult: "L-D",
}


class ActiveStateStore(Protocol):
    """「当前生效状态」的存取协议。``(env, target_id)`` 是键——env 隔离
    由调用方的实现保证，本模块只负责按这个键读写，不替实现兜底隔离。

    存的值形状随层级而异（``Playbook`` / 版本号 ``int`` / ``ToolSpec``
    或 ``None``），协议本身不对值的类型做约束——约束在
    ``execute_rollback`` 内部按层级分别处理。
    """

    def get_active(self, env: str, target_id: str) -> object | None: ...

    def set_active(self, env: str, target_id: str, value: object) -> None: ...


class InMemoryActiveStateStore:
    """进程内实现，供 sim/测试与「还没有真实部署状态表」的调用方使用。

    不是伪装成生产级存储——没有持久化、没有并发控制，只提供
    ``ActiveStateStore`` 协议要求的最小语义（按 ``(env, target_id)`` 读写、
    env 天然隔离，因为它们是键的一部分）。
    """

    def __init__(self) -> None:
        self._state: dict[tuple[str, str], object] = {}

    def get_active(self, env: str, target_id: str) -> object | None:
        return self._state.get((env, target_id))

    def set_active(self, env: str, target_id: str, value: object) -> None:
        self._state[(env, target_id)] = value


@dataclass(frozen=True)
class RollbackRecord:
    """一次回滚执行的审计记录。

    ``breaches`` 直接搬 ``GuardVerdict.breaches``——哪个指标破线、基线值、
    当前值、允许的劣化量，缺一不可（回滚发生了但审计不出「为什么」等于
    没发生）。``rolled_back_to`` 是人可读的回滚目标描述（剧本版本/prompt
    版本号/工具版本或注销），不要求调用方自己再翻译一遍回滚位的内部形状。
    """

    env: str
    target_id: str
    level: str                          # "L-A" | "L-B" | "L-C" | "L-D"
    breaches: tuple[GuardBreach, ...]
    rolled_back_to: str
    already_applied: bool               # True = 幂等短路，本次未产生新状态改变
    at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


def _infer_level(apply_result: AnyApplyResult) -> str:
    level = _LEVEL_BY_TYPE.get(type(apply_result))
    if level is None:
        raise ContractError(
            f"unrecognized apply result type {type(apply_result)!r} — "
            "rollback executor only knows the four narrow-path result "
            "types (ApplyResult/TextApplyResult/StructureApplyResult/"
            "ToolCodeApplyResult)")
    return level


def _rollback_position(level: str, apply_result: AnyApplyResult):
    """从 apply 结果里取出回滚位。要求 ``applied`` 为真——没真的部署过
    就没有「切回去」这回事，静默拿一个无意义的回滚位去执行比直接报错
    更危险（同 guard_metrics.py「缺数据 fail loud」同一哲学）。
    """
    if not apply_result.applied:
        raise ContractError(
            f"{level} apply result has applied=False (reason="
            f"{apply_result.reason!r}) — refusing to roll back a "
            "deployment that never actually took effect")

    if level == "L-A":
        position = apply_result.old_playbook
    elif level == "L-C":
        position = apply_result.rollback
    elif level == "L-B":
        position = apply_result.rollback_to_version
    elif level == "L-D":
        position = apply_result.rollback
    else:  # pragma: no cover — _infer_level 已经拦过未知层级
        raise ContractError(f"unknown rollback level {level!r}")

    if position is None:
        raise ContractError(
            f"{level} apply result claims applied=True but its rollback "
            "position is None — an applied deployment must always carry "
            "a rollback position; this is a contract violation upstream, "
            "not a normal 'nothing to roll back to'")
    return position


def _target_value(level: str, position):
    """回滚位 → 应该写入 store 的「新的当前生效状态」。多数层级回滚位
    本身就是要写入的值；L-D 的 deregister 分支例外——那种情况下「当前
    生效状态」是「没有」，不是某个对象。
    """
    if level == "L-D":
        rb: ToolRollback = position
        return rb.old_tool if rb.old_tool is not None else None
    return position


def _already_at_position(level: str, active: object | None, position) -> bool:
    if level == "L-D":
        rb: ToolRollback = position
        if rb.old_tool is not None:
            # restore 分支：目标是「变回某个具体旧版本」，active 为 None
            # （从未注册/已注销）当然不算已经在目标位置。
            if active is None:
                return False
            tool: ToolSpec = active
            return ((tool.name, tool.version)
                    == (rb.old_tool.name, rb.old_tool.version))
        # deregister 分支：目标状态就是「没有」——active 为 None（从未
        # 注册过，或已经被注销过）本身就是「已经在目标位置」，不是「还
        # 没做」，与 restore 分支的 None 语义相反，不能共用同一条判断。
        return active is None

    if active is None:
        return False
    if level in ("L-A", "L-C"):
        pb: Playbook = active
        target: Playbook = position
        return (pb.id, pb.version) == (target.id, target.version)
    if level == "L-B":
        return active == position
    return False  # pragma: no cover — _infer_level 已经拦过未知层级


def _describe(level: str, position) -> str:
    if level in ("L-A", "L-C"):
        pb: Playbook = position
        return f"playbook {pb.id} v{pb.version}"
    if level == "L-B":
        return f"prompt version {position}"
    if level == "L-D":
        rb: ToolRollback = position
        if rb.old_tool is not None:
            return f"tool {rb.old_tool.name} v{rb.old_tool.version} (restore)"
        return f"tool {rb.deregister_tool} (deregister)"
    raise ContractError(f"unknown rollback level {level!r}")  # pragma: no cover


def execute_rollback(verdict: GuardVerdict, apply_result: AnyApplyResult, *,
                     env: str, target_id: str,
                     store: ActiveStateStore) -> RollbackRecord | None:
    """消费一次 ``GuardVerdict``，必要时真的把 ``target_id`` 在 ``env``
    下的生效状态切回 ``apply_result`` 携带的回滚位。

    ``verdict.must_roll_back`` 为假直接返回 ``None``——指标健康就不产生
    任何回滚记录，不制造「查过但没做什么」的噪声审计条目。为真时：

    1. 从 ``apply_result`` 按其具体类型推断层级并取出回滚位（``applied``
       非真、回滚位为空都 fail loud，见 ``_rollback_position``）。
    2. 若当前生效状态已经等于回滚位（幂等短路），不再写 store，但仍返回
       一条 ``already_applied=True`` 的记录——调用方能看到「这次判定命中
       了，但状态本来就已经是回滚后的样子」，而不是误以为没发生过判定。
    3. 否则真的调用 ``store.set_active`` 切回去，返回
       ``already_applied=False`` 的记录。
    """
    if not verdict.must_roll_back:
        return None

    level = _infer_level(apply_result)
    position = _rollback_position(level, apply_result)
    active = store.get_active(env, target_id)
    already = _already_at_position(level, active, position)
    if not already:
        store.set_active(env, target_id, _target_value(level, position))

    return RollbackRecord(
        env=env, target_id=target_id, level=level, breaches=verdict.breaches,
        rolled_back_to=_describe(level, position), already_applied=already)
