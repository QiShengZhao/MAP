"""Playbook DSL 加载与校验（docs/phase2/dev/agent.md §4.3）。

把 YAML 剧本翻译成 `contracts.Playbook`。业务校验（版本号、
`observation_window > 0`、动作非空……）全在 `Playbook.__post_init__` 里，
加载器不重复做；加载器只负责契约本身管不到的两件事：

1. 缺字段时报「哪个剧本哪个字段缺了」，而不是一个裸 ``KeyError``——
   ``activation_lag`` / ``observation_window`` / ``attribution`` 故意不给
   默认值（引擎不变量第 2 条），缺了就该在这里被拒绝，而不是悄悄套用
   电商的假设去跑 SEO。
2. 校验 ``attribution`` / ``direction`` 这类 ``Literal`` 字段的取值——
   dataclass 的 ``Literal`` 类型注解在运行期不会自动校验，把 "holdout"
   拼成 "holdout2" 不会在构造期报错，只会在结算时静默走错分支（归因方法
   选错，实验结论直接失真）。加载器把这类拼写错误堵在剧本上线之前。
"""
from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

from agent.engine.contracts import (CandidateAction, ContractError, Expr,
                                  ExpectedEffect, Playbook, Rollback,
                                  Trigger)

_ATTRIBUTIONS = ("holdout", "switchback", "synthetic_control")
_DIRECTIONS = ("up", "down")


def _require(data: dict, key: str, where: str) -> Any:
    if key not in data:
        raise ContractError(f"{where}: missing required field {key!r}")
    return data[key]


def _load_trigger(data: Any, where: str) -> Trigger:
    if not isinstance(data, dict):
        raise ContractError(f"{where}.trigger: must be a mapping")
    signal = _require(data, "signal", f"{where}.trigger")
    condition = _require(data, "condition", f"{where}.trigger")
    return Trigger.of(signal=signal, condition=condition)


def _load_candidate_action(data: Any, where: str) -> CandidateAction:
    if not isinstance(data, dict):
        raise ContractError(f"{where}: must be a mapping")
    tool = _require(data, "tool", where)
    return CandidateAction(
        tool=tool,
        version=int(data.get("version", 1)),
        param_space=dict(data.get("param_space") or {}),
    )


def _load_expected_effect(data: Any, where: str) -> ExpectedEffect:
    if not isinstance(data, dict):
        raise ContractError(f"{where}.expected_effect: must be a mapping")
    signal = _require(data, "signal", f"{where}.expected_effect")
    direction = _require(data, "direction", f"{where}.expected_effect")
    min_delta = _require(data, "min_delta", f"{where}.expected_effect")
    if direction not in _DIRECTIONS:
        raise ContractError(
            f"{where}.expected_effect: direction must be one of "
            f"{_DIRECTIONS}, got {direction!r}")
    return ExpectedEffect(signal=signal, direction=direction,
                          min_delta=float(min_delta))


def _load_rollback(data: Any, where: str) -> Rollback | None:
    if data is None:
        return None
    if not isinstance(data, dict):
        raise ContractError(f"{where}.rollback: must be a mapping")
    tool = _require(data, "tool", f"{where}.rollback")
    return Rollback(tool=tool, params=dict(data.get("params") or {}))


def _load_guards(items: Any, where: str) -> tuple[Expr, ...]:
    if items is None:
        return ()
    if not isinstance(items, list):
        raise ContractError(f"{where}.guards: must be a list")
    out = []
    for i, source in enumerate(items):
        if not isinstance(source, str):
            raise ContractError(
                f"{where}.guards[{i}]: expected a string expression, "
                f"got {type(source).__name__}")
        out.append(Expr.compile(source))
    return tuple(out)


def playbook_from_dict(data: Any) -> Playbook:
    """把一份已解析的 dict（一个剧本）构造成 ``Playbook``。"""
    if not isinstance(data, dict):
        raise ContractError(
            f"playbook document must be a mapping, got {type(data).__name__}")
    where = data.get("id") or "<unnamed playbook>"

    attribution = _require(data, "attribution", where)
    if attribution not in _ATTRIBUTIONS:
        raise ContractError(
            f"{where}: attribution must be one of {_ATTRIBUTIONS}, "
            f"got {attribution!r}")

    candidate_actions_raw = _require(data, "candidate_actions", where)
    if not isinstance(candidate_actions_raw, list) or not candidate_actions_raw:
        raise ContractError(
            f"{where}: candidate_actions must be a non-empty list")

    return Playbook(
        id=_require(data, "id", where),
        version=int(_require(data, "version", where)),
        domain=_require(data, "domain", where),
        trigger=_load_trigger(_require(data, "trigger", where), where),
        activation_lag=str(_require(data, "activation_lag", where)),
        observation_window=str(_require(data, "observation_window", where)),
        attribution=attribution,
        candidate_actions=tuple(
            _load_candidate_action(a, f"{where}.candidate_actions[{i}]")
            for i, a in enumerate(candidate_actions_raw)),
        expected_effect=_load_expected_effect(
            _require(data, "expected_effect", where), where),
        guards=_load_guards(data.get("guards"), where),
        rollback=_load_rollback(data.get("rollback"), where),
    )


def load_playbook_yaml(text: str, *, source: str = "<string>") -> Playbook:
    """解析一份只含单个剧本的 YAML 文本。"""
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as e:
        raise ContractError(f"{source}: invalid YAML: {e}") from e
    try:
        return playbook_from_dict(data)
    except ContractError as e:
        raise ContractError(f"{source}: {e}") from e


def load_playbook_file(path: str | Path) -> Playbook:
    p = Path(path)
    return load_playbook_yaml(p.read_text(encoding="utf-8"), source=str(p))


def load_playbooks_dir(dir_path: str | Path) -> tuple[Playbook, ...]:
    """加载一个 domain pack 的 ``playbooks/`` 目录下全部 ``*.yaml``/``*.yml``。

    目录不存在返回空元组——domain pack 还没写剧本是合法状态，不是错误。
    """
    d = Path(dir_path)
    if not d.is_dir():
        return ()
    files = sorted(list(d.glob("*.yaml")) + list(d.glob("*.yml")))
    return tuple(load_playbook_file(f) for f in files)
