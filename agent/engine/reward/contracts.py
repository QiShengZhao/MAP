"""Process Reward 契约定稿（TASK 3B3-3；消费在 3F2-1，本任务只定契约不接实现）。

**这是 H6 冻结物**：本文件定义的两个类型（``ProcessRewardSignal`` /
``ProcessRewardProvider``）冻结后再改动要走变更单，不是随手改——与
``docs/phase2/dev/agent.md`` §3 六条引擎不变量、``agent.engine.contracts``
里各契约字段的冻结级别相同。冻结的理由：3F2-1（Process Reward 落地：
step 级 reward 标注轨迹，进策略训练信号）与更远的 3F（RL / Tool Policy /
Planning Policy / Routing Policy）都要在这两个类型上接线——契约形状一旦
落地又反复改，下游每次都要跟着返工。

## 范式延续：同 ``eval.judge`` 的注入式边界

``agent.engine.eval.judge`` 已经确立了「引擎只声明调用形状，不 import 任何
生产依赖」这条边界（该模块的 ``JudgeModelCaller``：真正的模型调用实现
——走哪个网关、算不算成本——活在引擎外，引擎侧只留一个 ``Protocol``）。
本文件是同一模式在 Process Reward 侧的延伸：谁来打这个 step 级分数（规则
打分器、还是训练出来的 Process Reward Model）、怎么打，一律不是引擎该
知道的事，引擎只声明「给我一个 step 描述，我还给你一个信号」这条最小
契约。

## 为什么 ``terms``/``objective_expr`` 的一致性校验（3B3-1/3B3-2/本任务
交付物#1）不出现在这里

``RewardSpec``/``RewardVersion``（``app.domain.reward_models``）与
``compute_reward``（``agent.intelligence.reward.compute``）都活在引擎外
——domain 层持久化 + intelligence 层窄通路，这是全仓既定分层（engine/
与 domain+infra/、intelligence/ 互不 import）。``ProcessRewardSignal`` 上
的 ``spec_key``/``reward_version`` 两个字段只是**值**（普通 str/int），
不是指向 ``RewardSpec`` 行的对象引用——引擎层拿到的是"这个信号归属于哪个
版本"这条事实的字面量，不持有、也不需要持有能查到那一行的能力。真正把
这两个字段与 ``RewardSpec`` 表对上号（校验版本存在、版本状态是否可用）
是消费方（3F2-1）连接持久层时的责任，不在本文件契约范围内。

## 为什么 ``step`` 的输入形状是自由 ``dict`` 而不是强类型对象

``JudgeModelCaller`` 的输入是 ``messages: tuple[dict, ...]``——同样是
「协议只锁调用形状，不锁数据形状」。这里延续同一选择，理由更强一层：
3F（RL / Tool Policy / Planning Policy / Routing Policy）目前还没有定案
"一个可被打分的执行步骤"该携带哪些字段——它可能是一次工具调用、一次
模型推理轮次、一次规划节点，不同策略域需要的上下文完全不同。如果本次
（3B3-3）就把 "step" 锁成一个带固定字段的 dataclass，等 3F 真正落地时
大概率发现字段不够用或用不上，届时改这个冻结类型就要走变更单——不如
从一开始就把"step 长什么样"的决定权留给调用方（3F2-1 及其具体策略域），
引擎侧只保证"给一个 step_id 标识 + 一个自由描述，换回一个
``ProcessRewardSignal``"这条契约成立。这不是偷懒少定义一个类型，是刻意
不去冻结一个还没有共识的形状。

## 与 ``contracts.Score``/``eval_models`` 的边界

``ProcessRewardSignal`` 不是 ``contracts.Score`` 的一部分，也不写它的任何
字段——Process Reward（§13 八种 Reward 类型之一）与 Eval 的三硬项/四软项
是两条完全独立的信号线（同 ``app.domain.reward_models`` 模块 docstring
"Evaluation 与 Reward 分离"一节的精神，延伸到这里：Process Reward 是
"训练用的逐步骤优化信号"，不是"这次输出行不行"的判定）。
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Protocol

from agent.engine.contracts import ContractError


@dataclass(frozen=True)
class ProcessRewardSignal:
    """一次 Process Reward 打分对单个执行步骤产出的信号。

    ``step_id``：该信号归属的执行步骤标识——由调用方在构造喂给
    ``ProcessRewardProvider`` 的 step 描述时一并约定，本类型只要求它
    非空，不规定格式（同一条轨迹内保持唯一是调用方的责任，不是本类型
    的构造期可验证属性）。

    ``step_kind``：这一步属于哪一类执行动作（如"调用工具"/"模型推理"/
    "终局输出"，具体分类体系由消费方定义）。刻意不在引擎层枚举穷尽的
    合法取值——3F 消费方的分类体系尚未定案，过早锁一个封闭词表，会让
    3F 落地时每加一个新分类都要给这个冻结契约开变更单；这里只要求非空，
    "非空字符串"是唯一能在契约层稳定断言、且不会束缚下游演化的约束。

    ``value``：该步骤的 reward 标量，允许为负（惩罚性步骤）。必须是
    有限浮点数——``NaN``/``inf`` 一律构造期拒绝，不产出一个下游拿去做
    梯度更新却是非法数值的信号（与 ``agent.intelligence.reward.compute``
    "结构损坏必须显式炸，不悄悄放行"同一原则的延伸）。

    ``rationale``：人类可读的打分理由（留痕/审计），允许为空——不是每
    个 provider 实现都产出可读理由（规则打分器可能没有）。

    ``spec_key``/``reward_version``：该信号归属的 ``RewardSpec`` 版本引用
    （字面量，不是对象引用，见模块 docstring 边界说明）。两者都不给
    默认值——一个没有版本归属的 Process Reward 信号在下游（3F 按版本
    切数据的既定钩子，见 ``docs/phase3/batch3B-plan.md``"后续批次钩子"）
    里是不可用的死信号，必须在构造期就暴露缺失，不能用空字符串/0 悄悄
    混过去（这是「判据静默做错事」预防在本契约上的落点）。
    """

    step_id: str
    step_kind: str
    value: float
    rationale: str
    spec_key: str
    reward_version: int

    def __post_init__(self) -> None:
        if not self.step_id:
            raise ContractError(
                "ProcessRewardSignal.step_id must not be empty")
        if not self.step_kind:
            raise ContractError(
                "ProcessRewardSignal.step_kind must not be empty")
        if isinstance(self.value, bool) or not isinstance(
                self.value, (int, float)):
            raise ContractError(
                f"ProcessRewardSignal.value must be numeric, got "
                f"{self.value!r}")
        if math.isnan(self.value) or math.isinf(self.value):
            raise ContractError(
                f"ProcessRewardSignal.value must be finite (not NaN/inf), "
                f"got {self.value!r}")
        if not self.spec_key:
            raise ContractError(
                "ProcessRewardSignal.spec_key must not be empty — a "
                "process reward signal with no RewardSpec version "
                "reference cannot be filtered/consumed by version "
                "downstream (3F)")
        if self.reward_version < 1:
            raise ContractError(
                "ProcessRewardSignal.reward_version must be >= 1, got "
                f"{self.reward_version!r}")


class ProcessRewardProvider(Protocol):
    """Process Reward 的注入点（消费在 3F2-1）。

    真正实现——规则打分器、或调用一个训练出来的 Process Reward Model——
    活在引擎外，与 ``loop.react`` 的 ``ModelCaller``、``eval.judge`` 的
    ``JudgeModelCaller`` 同一边界：引擎侧只声明这个可调用对象的输入/输出
    形状，不 import 任何具体计算依赖（规则集、RM 权重、``model_router``
    均不出现在本文件）。

    ``step_id``：与 ``step`` 描述的是同一个执行步骤，单独作为参数传入
    （而不是要求调用方把它塞进 ``step`` 字典里再由实现自己去掏）——
    这样每个实现不必约定"step_id 到底存在 step 字典的哪个键下"，协议
    本身把这条身份标识焊死在签名里。

    ``step``：自由字典，形状由调用方（3F2-1 及其具体策略域）决定——
    理由见模块 docstring「为什么 step 的输入形状是自由 dict」一节。

    返回值 ``ProcessRewardSignal.step_id`` 应当与传入的 ``step_id`` 一致
    （协议本身不做这层校验——是否校验、校验失败如何处理，是具体实现或
    调用方的责任，不属于这个最小契约）。
    """

    async def __call__(
            self, step_id: str, step: dict) -> ProcessRewardSignal: ...
