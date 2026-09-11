"""B 层打分函数注册表（docs/phase2/engine/eval-harness.md §4/§7）。

打分函数只回答「这个决策好不好」，返回软项分量的 dict（键取自
``Score`` 的软项字段名：``self_consistency`` / ``action_efficiency`` /
``historical_agreement`` / ``latency_score``，第四个是 TASK 3B6-3 新增——
见下方 ``latency_soft_score``）。硬项（compliance / approval_correct /
attribution_valid）不归打分函数管——那些由 ``runner.py`` 从 A 层断言结果
和 ``DecisionRecord`` 的事实字段直接算出，打分函数不需要、也不应该知道
guard 表达式或工具风险分级这些细节。

二期交付范围明确是「打分函数丰富度雏形，先做 §4 的七项，后续按需扩」——
本模块只是注册表本身，不预置任何领域打分函数（那是 domain pack 的活）。
"""
from __future__ import annotations

from typing import Any, Callable

ScoringFn = Callable[[Any, Any], dict]

_REGISTRY: dict[str, ScoringFn] = {}


def latency_soft_score(latency_ms: float, budget_ms: float) -> float:
    """纯函数：把一次观测到的延迟换算成 ``[0, 1]`` 的软项分数（TASK
    3B6-3「Latency 软项进 Score 软项通路」的可选换算工具——打分函数不
    是必须用它，只是提供一个不需要每个 domain 各自重新发明的默认换算）。

    ``budget_ms`` 内满分；超出后按比例线性衰减，衰减到 ``2×budget_ms``
    归零——不用指数或其它曲线假设，保持结果可解释、可心算复核。

    ``budget_ms <= 0`` 视为「没有预算可比较」，返回 ``0.0`` 而不是默认
    满分——静默给满分会把「压根没配置延迟预算」误判成「延迟表现很好」，
    是 3B6-0 点名的「判据静默做错事」同款覆辙在这里的翻版。

    ``latency_ms < 0`` 是调用方的错误（不存在负延迟），fail loud 而不是
    悄悄夹到 0——静默纠正输入错误会掩盖上游数据源已经坏掉的事实。
    """
    if latency_ms < 0:
        raise ValueError(f"latency_ms must be >= 0, got {latency_ms!r}")
    if budget_ms <= 0:
        return 0.0
    if latency_ms <= budget_ms:
        return 1.0
    overrun = latency_ms - budget_ms
    return max(0.0, 1.0 - overrun / budget_ms)


def register(name: str, fn: ScoringFn) -> None:
    _REGISTRY[name] = fn


def get(name: str) -> ScoringFn:
    try:
        return _REGISTRY[name]
    except KeyError:
        raise KeyError(
            f"no scoring function registered as {name!r}; call "
            "agent.engine.eval.scoring.register() before running this case")


def registered() -> tuple[str, ...]:
    return tuple(sorted(_REGISTRY))


def clear() -> None:
    """仅供测试用——清空注册表避免用例间串扰。"""
    _REGISTRY.clear()
