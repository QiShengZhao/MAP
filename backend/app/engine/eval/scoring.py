"""B 层打分函数注册表（docs/phase2/engine/eval-harness.md §4/§7）。

打分函数只回答「这个决策好不好」，返回软项分量的 dict（键取自
``Score`` 的软项字段名：``self_consistency`` / ``action_efficiency`` /
``historical_agreement``）。硬项（compliance / approval_correct /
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


def register(name: str, fn: ScoringFn) -> None:
    _REGISTRY[name] = fn


def get(name: str) -> ScoringFn:
    try:
        return _REGISTRY[name]
    except KeyError:
        raise KeyError(
            f"no scoring function registered as {name!r}; call "
            "app.engine.eval.scoring.register() before running this case")


def registered() -> tuple[str, ...]:
    return tuple(sorted(_REGISTRY))


def clear() -> None:
    """仅供测试用——清空注册表避免用例间串扰。"""
    _REGISTRY.clear()
