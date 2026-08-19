"""在线 eval 触发器契约（TASK 3B6-3，docs/phase3/batch3B-plan.md §8）。

**纯契约，不执行**：``batch3B-plan.md`` §8 明确「在线 eval 触发器契约……
执行在 3G」——本模块只声明「什么事件 + 什么条件应该触发哪个 suite」这个
数据形状，不订阅任何事件总线、不持有任何调度状态、不真的调用
``runner.run_suite``/``e2e.run_case_layer_c``。真正把 ``TriggerSpec`` 接到
事件流上、决定命中后怎么排队/限速/落库，是 3G 的工作——这里只是让 3G
接线时有一个双方都认的形状，不必现造。

**为什么放在 ``engine/eval/`` 而不是 ``intelligence/``**：触发器判定的是
「suite 门禁」这件引擎概念本身该在什么条件下被跑，与 ``contracts.Trigger``
（剧本触发器：什么信号满足什么条件该跑一次决策）是同一层次的抽象、同一种
「事件 + 条件 → 该做什么」的契约形状（比较 ``contracts.Trigger.of``），
只是触发的目标从「一次决策」换成了「一次 suite 评测」——两者都是 A 类
「域无关的调度契约」，理应与 ``contracts.py`` 的 ``Trigger`` 同属引擎层，
不是某个具体 domain 或某个具体持久化通道（``intelligence/eval_registry``）
才关心的东西。

**引擎纯度**：本文件不 import ``app.packs`` 的任何东西，不含任何领域
字面量（见 ``tests/test_engine_purity.py`` 断言 A），``matches()`` 是纯函数
（只读入参，不做 I/O、不碰时钟、不发事件）——这与 3G 执行层的职责边界是
本模块存在的全部意义：3G 负责「真的去监听、真的去调度」，本模块负责
「这次命中该不该算数」这一步可以被单独测试、单独复用的纯判定。
"""
from __future__ import annotations

from dataclasses import dataclass

from agent.engine.contracts import ContractError, Expr


@dataclass(frozen=True)
class TriggerSpec:
    """声明「``event`` 事件发生、且（可选）``condition`` 在事件负载上求值
    为真时，应该跑一次 ``suite_key`` 这个 eval suite」。

    ``name`` 是登记键（供 3G 调度层按名字去重/管理，本模块自身不做任何
    去重——去重是「持有一组 TriggerSpec 的调用方」的职责，不是单个
    dataclass 的职责，契约层不该替执行层预设一种集合管理方式）。

    ``condition`` 复用 ``contracts.Expr``（与 ``contracts.Trigger.condition``
    同一个表达式契约，不新造第二套条件语言）；``None`` 表示「事件发生即
    触发，没有额外筛选条件」。
    """

    name: str
    event: str
    suite_key: str
    condition: Expr | None = None
    description: str = ""

    def __post_init__(self) -> None:
        if not self.name:
            raise ContractError("TriggerSpec: name must be non-empty")
        if not self.event:
            raise ContractError(f"trigger {self.name!r}: event must be non-empty")
        if not self.suite_key:
            raise ContractError(
                f"trigger {self.name!r}: suite_key must be non-empty")

    @staticmethod
    def of(name: str, event: str, suite_key: str, condition: str | None = None,
          description: str = "") -> "TriggerSpec":
        """便捷构造：``condition`` 直接传表达式源码字符串（同
        ``contracts.Trigger.of`` 的调用习惯），``None``/空字符串都表示
        「无条件，事件发生即触发」——空字符串不视为一条要编译的表达式，
        避免调用方传了空串却被 ``Expr.compile("")`` 报出一个和意图无关的
        编译错误。"""
        compiled = Expr.compile(condition) if condition else None
        return TriggerSpec(name=name, event=event, suite_key=suite_key,
                           condition=compiled, description=description)

    def matches(self, event: str, variables: dict) -> bool:
        """纯判定：给定实际发生的事件名与事件负载变量，这个触发器是否
        命中。事件名必须精确相等（本契约不做通配符/前缀匹配——3G 若需要
        这类扩展匹配，是执行层的路由逻辑，不该悄悄塞进契约的相等语义
        里，让「这个 TriggerSpec 到底会不会被某个具体事件命中」变得要
        跑过一套匹配规则才能回答）；事件名相等之后，没有 ``condition``
        即直接判真，否则委托给 ``Expr.evaluate``——与
        ``contracts.Trigger`` 判定剧本是否该跑的逻辑同一模式，不新造
        第二套「条件求值」语义。
        """
        if event != self.event:
            return False
        if self.condition is None:
            return True
        return self.condition.evaluate(variables)
