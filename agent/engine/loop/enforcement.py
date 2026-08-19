"""工具执行的边界执法层（域无关）。

第一个 domain pack 的试点把「param_space → 守卫表达式 → 审批」三重闸写在了
pack 侧编排里；接第二个场景时发现要原样复制——这正是「引擎能力被留在
domain 里」的信号（契约文档的判据反过来用），于是上提到引擎层。

职责：站在 ``LoopStrategy`` 与工具执行体之间，把模型提出的每个调用按剧本
与契约裁决。三重闸全部通过才碰执行体；被拦的调用返回 ``{"blocked": 原因}``
让模型看到并继续，同时记入 ``blocked`` 审计列表。**执法在这里而不在模型
提示词里**——「模型的自由度只在剧本内」必须是机制，不是祈祷。

设计约定：

- 守卫/触发表达式的变量 = ``observe()`` ∪ ``facts(name, args)`` ∪ 本次调用
  参数。``facts`` 是可选的领域事实补充器（如按实体查成本价、算变动幅度），
  引擎不知道那些字段是什么，只负责合并进求值环境。
- 守卫只作用于剧本**候选动作**（会改世界的那些）；只读支持工具不受守卫
  约束——拦一个查询不是保护，是把「配额用尽」误伤成「失明」。
- 守卫无法求值（缺变量）按违规拦截：宁可误拦，不可让失效的护栏装作生效
  （与 ``contracts.Expr`` 的 fail-loud 立场一致）。
- 幂等键重复的调用直接跳过，防模型/脚本重复下发同一动作。
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from agent.engine.contracts import ContractError, Playbook
from agent.engine.registry import ToolRegistry, render_idempotency_key


@dataclass(frozen=True)
class BlockedCall:
    tool: str
    args: dict
    reason: str


@dataclass(frozen=True)
class _PermissivePolicy:
    """默认租户策略：不限制工具、不追加审批（契约自带的审批仍然生效——
    ``PolicyView.requires_approval`` 是并集语义，只能加严不能放松）。"""

    allowed_tools: tuple = ()
    approval_required_tools: tuple = ()


class GuardedToolExecutor:
    """实现 ``loop.react.ToolExecutor`` 协议的执法执行器。"""

    def __init__(self, registry: ToolRegistry, playbook: Playbook, *,
                 observe: Callable[[], dict],
                 facts: Callable[[str, dict], dict] | None = None,
                 approvals: frozenset[str] = frozenset(),
                 policy: Any = None,
                 idempotency_context: dict | None = None):
        self._registry = registry
        self._playbook = playbook
        self._observe = observe
        self._facts = facts
        self._view = registry.for_policy(policy or _PermissivePolicy())
        self._approvals = approvals
        self._idem_context = dict(idempotency_context or {})
        self._seen_keys: set[str] = set()
        self.executed: list[tuple[str, dict]] = []
        self.blocked: list[BlockedCall] = []

    @property
    def view(self):
        """本次执法所依据的策略视图（编排方取 LLM 可见的工具 schema 用，
        保证「模型看到的」与「执法认可的」永远是同一份）。"""
        return self._view

    # ------------------------------------------------------------ 三重闸

    def _candidate(self, name: str):
        for action in self._playbook.candidate_actions:
            if action.tool == name:
                return action
        return None

    def _check_param_space(self, name: str, args: dict) -> str | None:
        action = self._candidate(name)
        if action is None:
            return None
        for key, value in args.items():
            space = action.param_space.get(key)
            if space is None:
                return f"param_not_in_space:{key}"
            if isinstance(space, dict) and space:
                if "min" in space and value < space["min"]:
                    return f"param_below_min:{key}={value}"
                if "max" in space and value > space["max"]:
                    return f"param_above_max:{key}={value}"
            elif isinstance(space, list) and value not in space:
                return f"param_not_in_enum:{key}={value}"
        return None

    def _check_guards(self, variables: dict) -> str | None:
        try:
            violated = self._playbook.check_guards(variables)
        except ContractError as e:
            return f"guard_unevaluable:{e}"
        if violated:
            return f"guard_violated:{violated[0]}"
        return None

    # ------------------------------------------------------------ 执行

    async def __call__(self, name: str, args: dict):
        variables = {**self._observe(), **args}
        if self._facts is not None:
            variables = {**variables, **(self._facts(name, args) or {})}

        reason = self._check_param_space(name, args)
        if reason is None and self._candidate(name) is not None:
            reason = self._check_guards(variables)
        if reason is None and self._view.requires_approval(name, variables) \
                and name not in self._approvals:
            reason = "approval_required"
        if reason is not None:
            self.blocked.append(BlockedCall(tool=name, args=dict(args),
                                            reason=reason))
            return {"blocked": reason}

        reg = self._registry.get(name)
        key = render_idempotency_key(reg.spec, {**args, **self._idem_context})
        if key in self._seen_keys:
            return {"skipped": "duplicate_idempotency_key"}
        self._seen_keys.add(key)
        out = await reg.handler(**args)
        self.executed.append((name, dict(args)))
        return out
