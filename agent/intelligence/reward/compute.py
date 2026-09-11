"""Reward 计算窄通路（三期批次 3B3-2，docs/phase3/batch3B-plan.md §5）。

``compute_reward``：``EvalResult`` 字段 + ``DecisionOutcome`` 字段 → scalar +
分项。``persist_reward``：幂等落 ``reward_records``（PG 暂存，见
``app.domain.reward_models.RewardRecord``）。

## 求值方案：走 ``RewardSpec.terms``，不解析 ``objective_expr``

``RewardSpec.objective_expr`` 是公式的原始文本，``RewardSpec`` 模块 docstring
明确说了"编译/求值是消费方的事,不在本层"——本模块就是那个消费方,这里记录
选择：**按 ``terms`` 结构化列表算,不把 ``objective_expr`` 当代码执行**。

理由：
1. ``terms`` 已经是 ``objective_expr`` 的结构化拆解（``[{"name", "weight",
   "sign"}, ...]``），``RewardSpec`` docstring 原话——"让这个 scalar 由哪些
   具名信号、各多大权重组成可查询、可审计，不必解析表达式字符串"。既然
   落库时已经把公式拆成了这个形状，求值时再重新解析一遍字面文本是重复
   劳动，还多一个「两份表达（terms 与重新解析出的 AST）互相漂移」的风险
   面——同一公式该只有一份可执行的真相，落库时选的就是 ``terms``。
2. 全仓现成的两套表达式求值器（``app.risk.expression.SafeExpression`` /
   ``agent.engine.contracts.Expr``，后者包一层"未声明变量直接报错"）都是为
   **布尔护栏/断言**设计的——``SafeExpression.evaluate()`` 最终 `return
   bool(self._eval(...))`，把任意结果强制转真值，这对本任务要算的
   算术标量（比如负的 cost_penalty 贡献）是错的语义，不能直接复用；绕过
   公开的 ``evaluate()`` 去掏 ``_eval``/``_tree`` 私有属性又违反了那个
   模块自己的封装。与其在护栏 DSL 上叠一层"其实我要的是数值不是布尔值"
   的特例，不如老实按 terms 算——这也是全公式唯一需要的运算（加权求和），
   不需要一般化的表达式解释器。
3. ``objective_expr`` 仍然全须全尾存在 ``RewardSpec`` 行里，供人工审计
   对照"这个版本的公式字面上说的是什么"；本函数不读它，只是不拿它做
   计算输入，字段本身没有被这个决定作废。

## 缺失信号语义：显式炸，不补默认值

``spec.terms`` 里任何一项的 ``name`` 在 ``eval_result_fields`` 与
``outcome_fields`` 合并后的信号命名空间里找不到，判定为
``MissingSignalError``——不落 0、不落 ``None`` 参与运算。「用默认值静默
补」正是 batch3B-plan.md 反复点名的「判据静默做错事」复发模式：0 分的
``business_value`` 和"这个信号根本没被采集"是完全不同的两件事，前者是
一个看起来正常的负面分数，后者是管道缺口——把后者悄悄算成前者，会让一个
真实存在的数据缺口在下游（3F RM 训练）伪装成"这次决策的商业价值确实是
0"，且没有任何报错留痕。

一次调用里所有缺失的信号名会被**一次性收集齐**再抛出（不是找到第一个就
炸），调用方能一次看全"这个 spec 需要哪些字段、我漏传了哪些"，不必反复
试错。

## 纯函数与确定性

``compute_reward`` 不接收也不产生任何随时间/环境变化的状态——只读
``spec.terms``（已落库、不可变的历史版本行）与调用方传入的两个信号 dict，
纯算术求和，不碰随机数、不碰时钟、不碰会话。同一 ``RewardSpec`` 版本
（``spec_key`` + ``version`` 不变）+ 同一份输入字典 → 逐字段完全相同的
输出——这是 3B3-3 Reward Consistency Test 要钉死的前提，本函数从设计上
满足它，不需要额外的"确定性包装层"。
"""
from __future__ import annotations

from dataclasses import dataclass

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from agent.domain.models import now
from agent.domain.reward_models import RewardRecord, RewardSpec

# terms[i]["sign"] 的合法取值 → 符号乘子；非这两个值之一视为结构损坏
# （RewardSpec 落库时 reward_repo 不校验 term 内部结构,详见
# app.infra.reward_repo.apply_reward_update docstring——它只校验
# kind，terms 的形状是"结构化但未强校验"的自由 JSON，所以这里要防御）。
_SIGN_MULTIPLIER: dict[str, float] = {"+": 1.0, "-": -1.0}


class RewardComputationError(Exception):
    """RewardSpec 结构本身不可计算：``terms`` 为空、某个 term 缺
    ``name``/``weight``/``sign``、``sign`` 不在 ``{"+", "-"}`` 里、信号值
    不能转成 ``float``，或 ``persist_reward`` 收到与 ``computation`` 不匹配
    的 ``spec_row``。这一类是"调用方给错了东西"，不是"信号没采集"（那是
    ``MissingSignalError``），两者分开方便调用方分流处理：结构错误是
    bug，缺信号是数据管道缺口。
    """


class MissingSignalError(RewardComputationError):
    """``spec.terms`` 引用的信号名在 ``eval_result_fields``/
    ``outcome_fields`` 合并命名空间里找不到——显式炸，不用 0 静默补
    （模块 docstring「缺失信号语义」）。"""

    def __init__(self, spec_key: str, reward_version: int,
                missing: list[str]) -> None:
        self.spec_key = spec_key
        self.reward_version = reward_version
        self.missing = tuple(missing)
        super().__init__(
            f"reward spec {spec_key!r} v{reward_version} is missing "
            f"required signals: {sorted(self.missing)} — refusing to "
            "silently default them to 0 (「判据静默做错事」预防, "
            "docs/phase3/batch3B-plan.md)")


@dataclass(frozen=True)
class RewardComputation:
    """一次 ``compute_reward`` 调用的纯计算结果——不含任何 decision_id/
    eval_run_id 之类的落库上下文（那些是 ``persist_reward`` 的参数，不是
    计算本身的一部分,计算与落库上下文分离见模块 docstring 顶部）。

    ``components``：``{term_name: 该项加权贡献值}``。
    ``sum(components.values()) == scalar_value`` 是本类型的构造不变量,
    ``compute_reward`` 保证成立(见其实现)——3B3-2 交付物要求的"分项和与
    scalar 一致"就是这条不变量的字面测试化。
    """

    spec_key: str
    reward_version: int
    kind: str
    scalar_value: float
    components: dict[str, float]


def compute_reward(spec: RewardSpec, *, eval_result_fields: dict,
                   outcome_fields: dict) -> RewardComputation:
    """按 ``spec.terms`` 算 scalar + 分项。纯函数，不碰会话，不做 IO。

    ``eval_result_fields``/``outcome_fields`` 是调用方从
    ``EvalRegistryResult``/``DecisionOutcome`` 行组装出的"信号名 → 数值"
    字典（本函数不导入、也不依赖这两个 domain 模型的具体列名——它只认
    ``spec.terms`` 里出现的 ``name`` 键，两个来源在这里合并成一个信号
    命名空间；同名键以 ``outcome_fields`` 为准，调用方应避免让两个来源
    产出同名信号）。
    """
    if not spec.terms:
        raise RewardComputationError(
            f"reward spec {spec.spec_key!r} v{spec.version} has no terms "
            "to compute a reward from")

    signals: dict = {**eval_result_fields, **outcome_fields}

    missing: list[str] = []
    contributions: list[tuple[str, float]] = []
    for term in spec.terms:
        name = term.get("name")
        weight = term.get("weight")
        sign = term.get("sign")
        if not name or weight is None or sign not in _SIGN_MULTIPLIER:
            raise RewardComputationError(
                f"reward spec {spec.spec_key!r} v{spec.version} has a "
                f"malformed term: {term!r} (need name/weight/sign, sign "
                f"in {sorted(_SIGN_MULTIPLIER)})")
        if name not in signals:
            missing.append(name)
            continue
        raw = signals[name]
        try:
            raw_value = float(raw)
        except (TypeError, ValueError) as exc:
            raise RewardComputationError(
                f"signal {name!r} for spec {spec.spec_key!r} "
                f"v{spec.version} is not numeric: {raw!r}") from exc
        contributions.append(
            (name, _SIGN_MULTIPLIER[sign] * float(weight) * raw_value))

    if missing:
        raise MissingSignalError(spec.spec_key, spec.version, missing)

    components: dict[str, float] = {}
    for name, contribution in contributions:
        components[name] = components.get(name, 0.0) + contribution
    scalar_value = sum(contribution for _, contribution in contributions)

    return RewardComputation(
        spec_key=spec.spec_key, reward_version=spec.version, kind=spec.kind,
        scalar_value=scalar_value, components=components)


async def persist_reward(
        session: AsyncSession, spec_row: RewardSpec,
        computation: RewardComputation, *, decision_id: str,
        eval_run_id: str | None = None, tenant_id: str = "") -> RewardRecord:
    """幂等落 ``reward_records``：同一 ``(decision_id, spec_key,
    reward_version)`` 重复调用原地更新，不新增行——与
    ``EvalRegistryResult`` 的 ``(run_id, case_id)`` 幂等（见
    ``app.infra.eval_registry_repo.persist_result``）同一精神。

    ``spec_row`` 与 ``computation`` 的 ``spec_key``/版本必须一致——防止
    调用方传错配对（比如把 v1 的 ``spec_row`` 和用 v2 算出来的
    ``computation`` 搭在一起落库），这类调用方 bug 在写库前就地报错，
    不产出一行"spec_key 与 reward_version 自相矛盾"的脏数据。
    """
    if spec_row.spec_key != computation.spec_key \
            or spec_row.version != computation.reward_version:
        raise RewardComputationError(
            "spec_row/computation mismatch: "
            f"spec_row={spec_row.spec_key!r} v{spec_row.version} vs "
            f"computation={computation.spec_key!r} "
            f"v{computation.reward_version}")

    stmt = select(RewardRecord).where(
        RewardRecord.decision_id == decision_id,
        RewardRecord.spec_key == computation.spec_key,
        RewardRecord.reward_version == computation.reward_version)
    existing = (await session.execute(stmt)).scalar_one_or_none()

    fields = dict(
        eval_run_id=eval_run_id, scalar_value=computation.scalar_value,
        components=dict(computation.components), tenant_id=tenant_id,
        updated_at=now())
    if existing is not None:
        for key, value in fields.items():
            setattr(existing, key, value)
        await session.flush()
        return existing

    record = RewardRecord(
        decision_id=decision_id, spec_key=computation.spec_key,
        reward_version=computation.reward_version, **fields)
    session.add(record)
    await session.flush()
    return record
